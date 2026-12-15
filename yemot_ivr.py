"""Yemot single-API IVR flow.

The API extension asks Yemot to record audio, downloads the resulting recording
through the Yemot management API, transcribes it, and presents an approval menu.
Approved transcripts are uploaded as fresh .tts files using auto-numbering.
"""
import json
import logging
import os
import re
import sqlite3
import tempfile
import time
from pathlib import PurePosixPath
from urllib.parse import urljoin

import requests
from flask import request, Response

LOG = logging.getLogger(__name__)
YEMOT_API_BASE = os.getenv("YEMOT_API_BASE", "https://www.call2all.co.il/ym/api/")
YEMOT_TOKEN = os.getenv("YEMOT_TOKEN", "")
DB_PATH = os.getenv("IVR_DB_PATH", "/var/data/ivr_sessions.sqlite3")
DEFAULT_SAVE_PATH = os.getenv("YEMOT_SAVE_PATH", "7")
DEFAULT_RECORDINGS_PATH = os.getenv("YEMOT_RECORDINGS_PATH", "")


def _db():
    parent = os.path.dirname(DB_PATH)
    if parent:
        os.makedirs(parent, exist_ok=True)
    conn = sqlite3.connect(DB_PATH, timeout=20)
    conn.row_factory = sqlite3.Row
    conn.execute("""
        CREATE TABLE IF NOT EXISTS ivr_sessions (
            call_id TEXT PRIMARY KEY,
            phone TEXT,
            transcript TEXT,
            transcript_nikkud TEXT,
            recording_path TEXT,
            save_path TEXT,
            created_at INTEGER NOT NULL,
            updated_at INTEGER NOT NULL
        )
    """)
    conn.commit()
    return conn


def _reply(text):
    return Response(text.strip() + "\n", content_type="text/plain; charset=utf-8")


def _safe_folder(value):
    value = (value or "").strip().strip("/")
    if not value or ".." in PurePosixPath(value).parts or not re.fullmatch(r"[0-9A-Za-z_/-]+", value):
        raise ValueError("save_path must be a Yemot folder such as 7 or 2/7")
    return value


def _yemot_download(path):
    if not YEMOT_TOKEN:
        raise RuntimeError("YEMOT_TOKEN is not configured on the server")
    # The record value returned by Yemot is normally a slash-prefixed IVR path.
    clean = path.strip()
    if clean.startswith("ivr2:"):
        yemot_path = clean
    else:
        yemot_path = "ivr2:" + (clean if clean.startswith("/") else "/" + clean)
    response = requests.get(
        urljoin(YEMOT_API_BASE, "DownloadFile"),
        params={"token": YEMOT_TOKEN, "path": yemot_path},
        timeout=(10, 60),
    )
    response.raise_for_status()
    return response.content


def _yemot_upload_tts(text, folder):
    if not YEMOT_TOKEN:
        raise RuntimeError("YEMOT_TOKEN is not configured on the server")
    folder = _safe_folder(folder)
    # Yemot assigns the next available number in the folder. No old file is overwritten.
    response = requests.post(
        urljoin(YEMOT_API_BASE, "UploadFile"),
        data={
            "token": YEMOT_TOKEN,
            "path": f"ivr2:{folder}",
            "convertAudio": "0",
            "autoNumbering": "1",
            "tts": "1",
        },
        files={"file": ("transcript.tts", text.encode("utf-8"), "text/plain")},
        timeout=(10, 90),
    )
    response.raise_for_status()
    try:
        result = response.json()
    except ValueError:
        raise RuntimeError("Yemot upload returned an unexpected response")
    if result.get("responseStatus") not in (None, "OK") or result.get("messageCode"):
        raise RuntimeError("Yemot upload failed: " + json.dumps(result, ensure_ascii=False))
    return result


def _get_session(call_id):
    with _db() as conn:
        row = conn.execute("SELECT * FROM ivr_sessions WHERE call_id=?", (call_id,)).fetchone()
        return dict(row) if row else None


def _save_session(call_id, phone, transcript, recording_path, save_path, transcript_nikkud=""):
    now = int(time.time())
    with _db() as conn:
        conn.execute("""
            INSERT INTO ivr_sessions
              (call_id, phone, transcript, transcript_nikkud, recording_path, save_path, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(call_id) DO UPDATE SET
              phone=excluded.phone, transcript=excluded.transcript,
              transcript_nikkud=excluded.transcript_nikkud,
              recording_path=excluded.recording_path, save_path=excluded.save_path,
              updated_at=excluded.updated_at
        """, (call_id, phone, transcript, transcript_nikkud, recording_path, save_path, now, now))


def _menu(transcript, prompt=""):
    spoken = transcript.replace("&", " ו").replace("=", " ")
    intro = (prompt + " ") if prompt else ""
    return _reply(
        f"read=t-{intro}התמלול הוא: {spoken}. "
        "לשמיעת התמלול שוב הקישו 1. לאישור ושמירה הקישו 2. "
        "להקלטה מחדש הקישו 3. לביטול הקישו 4. "
        "לניקוד אוטומטי אופליין הקישו 5. לשמיעת גרסה מנוקדת הקישו 6. "
        "לתיקון באמצעות הקלטה חוזרת הקישו 7. לשמירת טיוטה הקישו 8."
        "=choice,,1,1,Digits,no"
    )


def register_yemot_routes(app, process_audio):
    @app.route("/yemot", methods=["GET", "POST"])
    def yemot_ivr():
        args = request.values
        call_id = (args.get("ApiCallId") or "").strip()
        phone = (args.get("ApiPhone") or "").strip()
        if not call_id:
            return _reply("id_list_message=t-לא התקבל מזהה שיחה. נא לנסות שוב.&go_to_folder=hangup")

        # A recording read is requested on the first pass. Yemot returns the
        # recording path in the 'record' parameter on the next API request.
        recording_path = (args.get("record") or "").strip()
        if not recording_path:
            return _reply(
                "read=t-אנא הקליטו את ההודעה לאחר הצליל. בסיום הקישו סולמית."
                "=record,,record"
            )

        session = _get_session(call_id)
        if session is None or session.get("recording_path") != recording_path:
            try:
                audio_data = _yemot_download(recording_path)
                with tempfile.NamedTemporaryFile(suffix=PurePosixPath(recording_path).suffix or ".wav") as tmp:
                    tmp.write(audio_data)
                    tmp.flush()
                    with open(tmp.name, "rb") as audio_file:
                        # Reuse the project's existing audio/transcription pipeline.
                        from werkzeug.datastructures import FileStorage
                        result = process_audio(audio_file.read(), PurePosixPath(recording_path).name)
                if isinstance(result, tuple):
                    payload, status = result
                    payload = payload.get_json() if hasattr(payload, "get_json") else payload
                    if status >= 400:
                        raise RuntimeError("Transcription failed")
                else:
                    payload = result.get_json() if hasattr(result, "get_json") else result
                transcript = (payload or {}).get("recognized_text", "").strip()
                if not transcript:
                    return _reply("id_list_message=t-לא הצלחתי לזהות דיבור ברור. נא לנסות להקליט מחדש.&read=t-להקלטה מחדש הקישו 3=choice,,1,1,Digits,no")
                save_path = _safe_folder(args.get("save_path") or DEFAULT_SAVE_PATH)
                _save_session(call_id, phone, transcript, recording_path, save_path)
                session = _get_session(call_id)
            except Exception:
                LOG.exception("Yemot recording processing failed")
                return _reply("id_list_message=t-אירעה שגיאה בעיבוד ההקלטה. נא לנסות שוב מאוחר יותר.&go_to_folder=hangup")

        choice = (args.get("choice") or "").strip()
        transcript = session["transcript"]
        if choice in ("", "1"):
            return _menu(transcript)
        if choice == "2":
            try:
                uploaded = _yemot_upload_tts(transcript, session["save_path"])
                LOG.info("Approved transcript uploaded: call=%s phone=%s result=%s",
                         call_id, phone, uploaded)
                with _db() as conn:
                    conn.execute("DELETE FROM ivr_sessions WHERE call_id=?", (call_id,))
                return _reply("id_list_message=t-התמלול אושר ונשמר בהצלחה. תודה.&go_to_folder=hangup")
            except Exception:
                LOG.exception("Yemot TTS upload failed")
                return _reply("id_list_message=t-לא הצלחתי לשמור את הקובץ. ההודעה נשארה ממתינה. נא לפנות למנהל המערכת.&go_to_folder=hangup")
        if choice == "3":
            with _db() as conn:
                conn.execute("DELETE FROM ivr_sessions WHERE call_id=?", (call_id,))
            return _reply("read=t-אנא הקליטו מחדש את ההודעה לאחר הצליל.=record,,record")
        if choice == "4":
            with _db() as conn:
                conn.execute("DELETE FROM ivr_sessions WHERE call_id=?", (call_id,))
            return _reply("id_list_message=t-ההודעה בוטלה.&go_to_folder=hangup")
        if choice == "5":
            return _reply("id_list_message=t-מנוע הניקוד האופליין טרם הותקן. האפשרות תופעל לאחר הוספת מודל ניקוד מקומי.&" + _menu(transcript))
        if choice == "6":
            return _reply("id_list_message=t-עדיין אין גרסה מנוקדת. תחילה יש להפעיל את מנוע הניקוד האופליין.&" + _menu(transcript))
        if choice == "7":
            return _reply("id_list_message=t-לתיקון מילים נא להקליט מחדש את ההודעה. הקישו 3 להקלטה מחדש.&" + _menu(transcript))
        if choice == "8":
            return _reply("id_list_message=t-הטיוטה נשמרה זמנית. לאישור ושמירה בשלוחת היעד הקישו 2.&" + _menu(transcript))
        return _menu(transcript)
