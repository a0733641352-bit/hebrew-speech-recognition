import io, os, tempfile, logging, ipaddress, socket
from urllib.parse import urlparse
import requests
from flask import Flask, request, jsonify
from werkzeug.utils import secure_filename
from pydub import AudioSegment
import speech_recognition as sr
from rapidfuzz import process, fuzz

logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"),
                    format="%(asctime)s | %(levelname)s | %(message)s")
app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = int(os.getenv("MAX_UPLOAD_MB", "25")) * 1024 * 1024
app.config["JSON_AS_ASCII"] = False
KEYWORDS = [x.strip() for x in os.getenv(
    "KEYWORDS", "בני ברק,ירושלים,תל אביב,חיפה,אשדוד"
).split(",") if x.strip()]
MATCH_THRESHOLD = int(os.getenv("MATCH_THRESHOLD", "80"))
SILENCE_MS = int(os.getenv("SILENCE_MS", "1000"))
ALLOWED_HOSTS = {x.strip().lower() for x in os.getenv("AUDIO_URL_ALLOWED_HOSTS", "").split(",") if x.strip()}

def validate_remote_url(url):
    p = urlparse(url)
    if p.scheme != "https" or not p.hostname or p.username or p.password:
        raise ValueError("file_url must be a valid HTTPS URL")
    host = p.hostname.lower()
    if ALLOWED_HOSTS and host not in ALLOWED_HOSTS:
        raise ValueError("This audio host is not allowlisted")
    try:
        infos = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
        for info in infos:
            ip = ipaddress.ip_address(info[4][0])
            if not ip.is_global:
                raise ValueError("Private or local network addresses are not allowed")
    except socket.gaierror:
        raise ValueError("Could not resolve audio host")
    return url

def load_audio(data, filename="audio.wav"):
    # pydub/FFmpeg detects WAV, MP3, OGG, FLAC and other supported formats.
    suffix = os.path.splitext(secure_filename(filename))[1] or ".audio"
    with tempfile.NamedTemporaryFile(suffix=suffix) as tmp:
        tmp.write(data); tmp.flush()
        audio = AudioSegment.from_file(tmp.name)
    silence = AudioSegment.silent(duration=SILENCE_MS, frame_rate=audio.frame_rate)
    return silence + audio + silence

def transcribe(audio):
    recognizer = sr.Recognizer()
    recognizer.dynamic_energy_threshold = True
    with tempfile.NamedTemporaryFile(suffix=".wav") as tmp:
        audio.export(tmp.name, format="wav")
        with sr.AudioFile(tmp.name) as source:
            sample = recognizer.record(source)
    try:
        return recognizer.recognize_google(sample, language="he-IL"), None
    except sr.UnknownValueError:
        return "", "לא זוהה דיבור ברור בהקלטה"
    except sr.RequestError as exc:
        logging.exception("Speech service request failed")
        return None, f"שירות התמלול אינו זמין כרגע: {exc}"

def best_match(text):
    if not text or not KEYWORDS:
        return None, None
    result = process.extractOne(text, KEYWORDS, scorer=fuzz.ratio)
    if result and result[1] >= MATCH_THRESHOLD:
        return result[0], round(result[1], 1)
    return None, round(result[1], 1) if result else None

def process_audio(data, filename):
    audio = load_audio(data, filename)
    recognized, error = transcribe(audio)
    if recognized is None:
        return jsonify({"error": error}), 502
    matched, score = best_match(recognized)
    return jsonify({
        "recognized_text": recognized,
        "matched_word": matched,
        "match_score": score,
        "language": "he-IL",
        "silence_added_ms": SILENCE_MS,
        "keywords_enabled": bool(KEYWORDS)
    })

@app.get("/")
def index():
    return jsonify({"service": "Hebrew Speech Recognition", "status": "ok",
                    "endpoints": ["/health", "/transcribe", "/upload_audio"]})

@app.get("/health")
def health():
    return jsonify({"status": "ok"})

@app.post("/transcribe")
def transcribe_upload():
    f = request.files.get("file")
    if not f:
        return jsonify({"error": "נא לצרף קובץ בשדה file"}), 400
    try:
        data = f.read()
        if not data:
            return jsonify({"error": "הקובץ ריק"}), 400
        return process_audio(data, f.filename or "audio.wav")
    except Exception as exc:
        logging.exception("Audio processing failed")
        return jsonify({"error": "לא ניתן לעבד את קובץ השמע", "details": str(exc)}), 400

@app.get("/upload_audio")
def upload_audio_url():
    url = request.args.get("file_url", "")
    if not url:
        return jsonify({"error": "Missing file_url parameter"}), 400
    try:
        validate_remote_url(url)
        response = requests.get(url, timeout=(5, 20), stream=True,
                                headers={"User-Agent": "HebrewSpeechRecognition/1.0"})
        response.raise_for_status()
        chunks, total = [], 0
        for chunk in response.iter_content(65536):
            total += len(chunk)
            if total > app.config["MAX_CONTENT_LENGTH"]:
                return jsonify({"error": "Audio file is too large"}), 413
            chunks.append(chunk)
        data = b"".join(chunks)
        return process_audio(data, urlparse(url).path or "audio.wav")
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except requests.RequestException as exc:
        return jsonify({"error": "Failed to download audio file", "details": str(exc)}), 400
    except Exception as exc:
        logging.exception("Remote audio processing failed")
        return jsonify({"error": "Audio processing failed", "details": str(exc)}), 500

@app.errorhandler(413)
def too_large(_):
    return jsonify({"error": "קובץ השמע גדול מהמותר"}), 413

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.getenv("PORT", "10000")))


# --- Yemot single-API recording/transcription workflow -----------------------
# Yemot sends API extension fields as form values when api_url_post=yes.
# Never log request values: they may contain the system token and caller details.
import sqlite3
import time
from urllib.parse import urljoin

YEMOT_API_BASE = "https://www.call2all.co.il/ym/api/"
SESSION_DB = os.getenv("YEMOT_SESSION_DB", "/tmp/yemot_sessions.sqlite3")
YEMOT_MAX_TEXT = int(os.getenv("YEMOT_MAX_TEXT", "3500"))

def _session_db():
    con = sqlite3.connect(SESSION_DB, timeout=10)
    con.execute("""CREATE TABLE IF NOT EXISTS ivr_sessions (
        call_id TEXT PRIMARY KEY, phone TEXT, transcript TEXT NOT NULL,
        created_at INTEGER NOT NULL, updated_at INTEGER NOT NULL
    )""")
    con.execute("DELETE FROM ivr_sessions WHERE updated_at < ?", (int(time.time()) - 7200,))
    con.commit()
    return con

def _field(*names, default=""):
    for name in names:
        value = request.form.get(name)
        if value is not None:
            return value.strip()
    return default

def _api_text(text):
    # Yemot's API response is plain text, not JSON.
    return app.response_class(text, mimetype="text/plain; charset=utf-8")

def _safe_folder(value):
    value = (value or "").strip()
    if not value.startswith("ivr2:/") or value.endswith("/") or ".." in value or "\\x00" in value:
        raise ValueError("נתיב תיקייה לא תקין. יש להשתמש ב-ivr2:/מספר-תיקייה וללא / בסוף")
    return value

def _upload_yemot_tts(token, folder, text_value):
    """Upload one UTF-8 TTS file using Yemot's qqfile + ?done flow."""
    import uuid
    url = urljoin(YEMOT_API_BASE, "UploadFile")
    payload = text_value.encode("utf-8")
    upload_id = str(uuid.uuid4())
    filename = "transcript.tts"
    common = {"token": token, "path": folder, "qquuid": upload_id,
              "qqfilename": filename, "qqtotalfilesize": str(len(payload)),
              "qqtotalparts": "1"}
    files = {"qqfile": (filename, payload, "text/plain; charset=utf-8")}
    first = requests.post(url, data={**common, "uploader": "yemot-admin"},
                          files=files, timeout=(8, 45))
    first.raise_for_status()
    final = requests.post(url + "?done",
                          data={**common, "convertAudio": "0",
                                "autoNumbering": "true", "tts": "1"},
                          timeout=(8, 45))
    final.raise_for_status()
    try:
        result = final.json()
    except ValueError as exc:
        raise RuntimeError("ימות המשיח החזירה תשובה שאינה JSON בהעלאת TTS") from exc
    if result.get("responseStatus") not in (None, "OK", "ok", 0, "0"):
        raise RuntimeError(str(result.get("message") or "העלאת TTS נכשלה"))
    if result.get("messageCode") not in (None, 0, "0"):
        raise RuntimeError(str(result.get("message") or "העלאת TTS נכשלה"))
    return result

@app.post("/yemot")
def yemot_single_api():
    """
    Single Yemot API extension state machine.
    Configure api_url_post=yes so the token is sent in the POST body, not URL.
    Initial input field: TRANSCRIPT (Yemot voice recognition).
    Follow-up read field: ACTION (1=approve, 2=redo/cancel menu, 3=cancel).
    """
    try:
        if not request.form:
            return _api_text("id_list_message=t-נדרשת בקשת POST עם נתוני השלוחה")
        call_id = _field("ApiCallId", "api_call_id")
        token = _field("yemot_token")
        raw_target_folder = _field("save_to_folder")
        if not raw_target_folder:
            return _api_text("id_list_message=t-לא הוגדרה תיקיית שמירת תמלולים")
        target_folder = raw_target_folder.strip()
        if not target_folder.startswith("ivr2:/"):
            target_folder = "ivr2:/" + target_folder.lstrip("/")
        target_folder = _safe_folder(target_folder)
        transcript = _field("TRANSCRIPT", "transcript")
        action = _field("ACTION", "action")
        phone = _field("ApiPhone", "api_phone")
        if not call_id:
            return _api_text("id_list_message=t-חסר מזהה שיחה")
        if not token:
            return _api_text("id_list_message=t-חסר טוקן ימות המשיח בהגדרות השלוחה")
        if not target_folder:
            return _api_text("id_list_message=t-לא הוגדרה תיקיית שמירת תמלולים")

        con = _session_db()
        try:
            row = con.execute(
                "SELECT transcript FROM ivr_sessions WHERE call_id=?", (call_id,)
            ).fetchone()

            if transcript and not action:
                transcript = transcript[:YEMOT_MAX_TEXT].strip()
                if not transcript:
                    return _api_text("id_list_message=t-לא זוהה דיבור ברור&read=t-להקלטה מחדש הקישו אחת לביטול הקישו שלוש=ACTION,,1,1,7,Digits")
                now = int(time.time())
                con.execute(
                    """INSERT INTO ivr_sessions(call_id,phone,transcript,created_at,updated_at)
                       VALUES(?,?,?,?,?) ON CONFLICT(call_id) DO UPDATE SET
                       phone=excluded.phone, transcript=excluded.transcript, updated_at=excluded.updated_at""",
                    (call_id, phone, transcript, now, now)
                )
                con.commit()
                # id_list_message can be followed by read; read is the next user
                # input cycle, after which Yemot calls this same API extension again.
                safe_preview = transcript.replace("&", " ו").replace("=", " ").replace("\n", " ")
                return _api_text(
                    "id_list_message=t-הטקסט שזוהה הוא " + safe_preview +
                    "&read=t-לאישור ושמירה הקישו אחת להקלטה מחדש הקישו שתיים לביטול הקישו שלוש=ACTION,,1,1,10,Digits"
                )

            if action == "1":
                if not row:
                    return _api_text("id_list_message=t-פג תוקף התמלול. נא להתחיל מחדש")
                text_to_save = row[0]
                uploaded = _upload_yemot_tts(token, target_folder, text_to_save)
                con.execute("DELETE FROM ivr_sessions WHERE call_id=?", (call_id,))
                con.commit()
                return _api_text("id_list_message=t-ההודעה נשמרה בהצלחה")
            if action == "2":
                con.execute("DELETE FROM ivr_sessions WHERE call_id=?", (call_id,))
                con.commit()
                return _api_text("id_list_message=t-נא לחייג שוב ולהקליט מחדש")
            if action == "3":
                con.execute("DELETE FROM ivr_sessions WHERE call_id=?", (call_id,))
                con.commit()
                return _api_text("id_list_message=t-הפעולה בוטלה")
            if row:
                return _api_text(
                    "id_list_message=t-לא זוהתה בחירה&read=t-לאישור ושמירה הקישו אחת להקלטה מחדש הקישו שתיים לביטול הקישו שלוש=ACTION,,1,1,10,Digits"
                )
            return _api_text("id_list_message=t-נא להקליט הודעה")
        finally:
            con.close()
    except Exception:
        # Deliberately omit exception details and request data to avoid leaking tokens.
        logging.exception("Yemot API workflow failed")
        return _api_text("id_list_message=t-אירעה תקלה בשמירה. נא לנסות שוב")
