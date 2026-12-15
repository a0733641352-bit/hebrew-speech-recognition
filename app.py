import io, os, tempfile, logging, ipaddress, socket
from urllib.parse import urlparse
import requests
from flask import Flask, request, jsonify
from werkzeug.utils import secure_filename
from pydub import AudioSegment
import speech_recognition as sr
from rapidfuzz import process, fuzz
from tts_routes import register_tts_blueprint

logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"),
                    format="%(asctime)s | %(levelname)s | %(message)s")
app = Flask(__name__)
register_tts_blueprint(app)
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
