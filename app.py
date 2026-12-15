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
    """Normalize a Yemot folder to the documented ivr2:<folder> form."""
    value = (value or "").strip().replace("\\", "/")
    if value.startswith("ivr2:"):
        value = value[5:]
    value = value.strip("/")
    if not value or ".." in value or "\x00" in value:
        raise ValueError("נתיב תיקייה לא תקין")
    return "ivr2:" + value

def _safe_file_path(value):
    """Normalize a recording path received from the Yemot RECORD_PATH field."""
    value = (value or "").strip().replace("\\", "/")
    if not value:
        raise ValueError("לא התקבל נתיב הקלטה מימות המשיח")
    if value.startswith("ivr2:"):
        value = value[5:]
    value = value.lstrip("/")
    if not value or ".." in value or "\x00" in value:
        raise ValueError("נתיב ההקלטה אינו תקין")
    return "ivr2:" + value

def _yemot_download(token, path):
    """Download a recording from Yemot; DownloadFile returns the raw file bytes."""
    url = urljoin(YEMOT_API_BASE, "DownloadFile")
    candidates = [path]
    if not os.path.splitext(path)[1]:
        candidates.extend([path + ".wav", path + ".WAV", path + ".mp3"])
    last_status = None
    for candidate in candidates:
        response = requests.get(
            url, params={"token": token, "path": candidate},
            timeout=(8, 45), allow_redirects=True
        )
        last_status = response.status_code
        if response.status_code == 200 and response.content:
            content_type = (response.headers.get("Content-Type") or "").lower()
            if "json" not in content_type:
                return response.content, candidate
        response.close()
    raise RuntimeError(f"לא ניתן להוריד את ההקלטה מימות המשיח (HTTP {last_status})")

def _yemot_upload(token, folder, filename, payload, *, tts=False, convert_audio=False):
    """Upload one file using Yemot's documented single-file multipart UploadFile API."""
    url = urljoin(YEMOT_API_BASE, "UploadFile")
    target = folder.rstrip("/") + "/" + secure_filename(filename)
    params = {
        "token": token,
        "path": target,
        "tts": "1" if tts else "0",
        "convertAudio": "1" if convert_audio else "0",
        "autoNumbering": "false",
    }
    files = {"qqfile": (filename, payload, "text/plain; charset=utf-8" if tts else "application/octet-stream")}
    response = requests.post(url, params=params, files=files, timeout=(8, 60))
    response.raise_for_status()
    try:
        result = response.json()
    except ValueError:
        raise RuntimeError("ימות המשיח החזירה תשובה לא תקינה בהעלאת הקובץ")
    if result.get("responseStatus") != "OK":
        raise RuntimeError(str(result.get("message") or result.get("messageCode") or "העלאת הקובץ נכשלה"))
    return result

def _save_yemot_session(con, call_id, phone, transcript):
    now = int(time.time())
    con.execute(
        """INSERT INTO ivr_sessions(call_id,phone,transcript,created_at,updated_at)
           VALUES(?,?,?,?,?) ON CONFLICT(call_id) DO UPDATE SET
           phone=excluded.phone, transcript=excluded.transcript, updated_at=excluded.updated_at""",
        (call_id, phone, transcript, now, now)
    )
    con.commit()

def _read_prompt(transcript, action_field="ACTION"):
    # API responses are ampersand-separated actions; read uses '=' between
    # its spoken prompt and the input specification (per Yemot API module docs).
    safe = transcript.replace("&", " ו").replace("=", " ").replace("\r", " ").replace("\n", " ")
    prompt = "id_list_message=t-הטקסט שזוהה הוא " + safe
    read = (
        "read=t-לאישור ושמירה הקישו אחת, להקלטה מחדש הקישו שתיים, "
        "לביטול הקישו שלוש=" + action_field + ",,1,1,1,No,,,,,,Ok,next"
    )
    return prompt + "&" + read

@app.post("/yemot")
def yemot_single_api():
    """
    One API extension workflow:
    1) Yemot records audio and posts RECORD_PATH.
    2) This endpoint downloads and transcribes it.
    3) ACTION=1 approves, ACTION=2 requests a new recording, ACTION=3 cancels.
    """
    try:
        if request.method != "POST":
            return _api_text("id_list_message=t-נדרשת בקשת POST")
        if not request.form:
            logging.warning("Yemot request arrived without form fields")
            return _api_text("id_list_message=t-התקבלה פנייה ללא נתוני הקלטה")

        # Do not log field values: token, phone and recording path are sensitive.
        call_id = _field("ApiCallId", "api_call_id", "CallId")
        if not call_id:
            call_id = _field("ApiPhone", "api_phone") + "-" + str(int(time.time()))
        token = _field("yemot_token")
        action = _field("ACTION_RETRY", "ACTION", "action")
        phone = _field("ApiPhone", "api_phone")
        original_folder_value = _field("save_original_to_folder")
        transcript_folder_value = _field("save_transcripts_to_folder")
        tts_folder_value = _field("save_tts_to_folder", "save_to_folder")

        if not token:
            return _api_text("id_list_message=t-חסר טוקן ימות המשיח בהגדרות השלוחה")

        con = _session_db()
        try:
            row = con.execute(
                "SELECT transcript FROM ivr_sessions WHERE call_id=?", (call_id,)
            ).fetchone()

            if action == "1":
                transcript_value = row[0] if row else ""
                # Recover a draft from Yemot storage if Render's temporary DB was restarted.
                if not transcript_value and transcript_folder_value:
                    try:
                        draft_path = _safe_folder(transcript_folder_value) + "/DRAFT_" + secure_filename(call_id) + ".txt"
                        draft_bytes, _ = _yemot_download(token, draft_path)
                        transcript_value = draft_bytes.decode("utf-8-sig").strip()
                    except Exception:
                        transcript_value = ""
                if not transcript_value:
                    return _api_text("id_list_message=t-לא נמצא תמלול לאישור. נא להתחיל מחדש")
                if not tts_folder_value:
                    return _api_text("id_list_message=t-לא הוגדרה תיקיית קובצי TTS")
                folder = _safe_folder(tts_folder_value)
                text_to_save = transcript_value
                # Unique filename avoids overwriting earlier approved messages.
                filename = "TTS_" + secure_filename(call_id) + ".tts"
                _yemot_upload(token, folder, filename, text_to_save.encode("utf-8"), tts=True)
                con.execute("DELETE FROM ivr_sessions WHERE call_id=?", (call_id,))
                con.commit()
                return _api_text("id_list_message=t-ההודעה נשמרה בהצלחה")

            if action == "2":
                con.execute("DELETE FROM ivr_sessions WHERE call_id=?", (call_id,))
                con.commit()
                return _api_text("read=t-נא להקליט מחדש לאחר הצליל ולסיום להקיש סולמית=NEW_RECORD,,record,/9,,no,yes")
            if action == "3":
                con.execute("DELETE FROM ivr_sessions WHERE call_id=?", (call_id,))
                con.commit()
                return _api_text("id_list_message=t-הפעולה בוטלה")

            # Yemot's recording action posts the path under the configured variable
            # name (RECORD_PATH). CCC and rapi are accepted for older configurations.
            recording_path_value = _field("NEW_RECORD", "RECORD_PATH", "record_path", "CCC", "rapi", "stockname")
            if not recording_path_value:
                if row:
                    return _api_text(_read_prompt(row[0]))
                logging.warning("Yemot POST arrived but contained no recording-path field")
                return _api_text("id_list_message=t-לא התקבל נתיב הקלטה. יש לבדוק את הגדרת api_000")

            if not original_folder_value or not transcript_folder_value:
                return _api_text("id_list_message=t-חסרות תיקיות שמירה. יש להגדיר save_original_to_folder וגם save_transcripts_to_folder")

            source_path = _safe_file_path(recording_path_value)
            audio_bytes, resolved_source_path = _yemot_download(token, source_path)
            if len(audio_bytes) > app.config["MAX_CONTENT_LENGTH"]:
                return _api_text("id_list_message=t-ההקלטה גדולה מהמותר")

            recognized, error = transcribe(load_audio(audio_bytes, resolved_source_path))
            if recognized is None:
                logging.error("Transcription service failed for a Yemot recording")
                return _api_text("id_list_message=t-שירות התמלול אינו זמין כרגע. נא לנסות שוב")
            if not recognized.strip():
                return _api_text("id_list_message=t-לא זוהה דיבור ברור. נא להקליט מחדש")

            # Keep a permanent copy of the original audio and transcript in the
            # user-selected Yemot folders; Render's temporary filesystem is not used.
            original_folder = _safe_folder(original_folder_value)
            transcript_folder = _safe_folder(transcript_folder_value)
            safe_id = secure_filename(call_id) or str(int(time.time()))
            ext = os.path.splitext(resolved_source_path)[1] or ".wav"
            _yemot_upload(
                token, original_folder, "REC_" + safe_id + "_" + str(int(time.time())) + ext,
                audio_bytes, convert_audio=False
            )
            _yemot_upload(
                token, transcript_folder, "DRAFT_" + safe_id + ".txt",
                recognized.encode("utf-8"), tts=False
            )

            _save_yemot_session(con, call_id, phone, recognized[:YEMOT_MAX_TEXT].strip())
            return _api_text(_read_prompt(recognized[:YEMOT_MAX_TEXT].strip(), "ACTION_RETRY" if _field("NEW_RECORD") else "ACTION"))
        finally:
            con.close()
    except Exception:
        logging.exception("Yemot API workflow failed")
        return _api_text("id_list_message=t-אירעה תקלה בעיבוד ההקלטה או בשמירה. נא לנסות שוב")

