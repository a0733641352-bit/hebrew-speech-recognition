"""Lazy-loaded BlueTTS integration for the existing Flask service.

The recognition endpoints remain independent. The model is downloaded from the
public Hugging Face bundle only on the first synthesis request and cached locally.
"""
import io
import logging
import os
import threading
import time
from pathlib import Path

from flask import jsonify, request, send_file

log = logging.getLogger(__name__)
MODEL_REPO = os.getenv("BLUE_TTS_MODEL_REPO", "notmax123/BlueV3-onnx")
MODEL_DIR = Path(os.getenv("BLUE_TTS_MODEL_DIR", "/tmp/bluev3_onnx"))
MAX_TEXT_CHARS = int(os.getenv("BLUE_TTS_MAX_CHARS", "3000"))
API_KEY = os.getenv("BLUE_TTS_API_KEY", "")

MALE_VOICES = {
    "adam", "daniel", "david", "jonathan", "ethan", "michael", "ariel"
}
ALL_VOICES = MALE_VOICES | {
    "maya", "noa", "lily", "tamar", "shira", "yael", "emma", "sara"
}

_model = None
_model_voice = None
_model_lock = threading.Lock()


def _authorized():
    if not API_KEY:
        return False
    supplied = request.headers.get("Authorization", "")
    return supplied == f"Bearer {API_KEY}"


def _load_tts(voice):
    global _model, _model_voice
    with _model_lock:
        if _model is not None and _model_voice == voice:
            return _model

        from huggingface_hub import snapshot_download
        from blue_onnx import BlueTTS

        MODEL_DIR.parent.mkdir(parents=True, exist_ok=True)
        bundle = Path(snapshot_download(
            repo_id=MODEL_REPO,
            allow_patterns=["onnx/*", "voices/*", "frontend/*"],
            local_dir=str(MODEL_DIR),
        ))
        voice_file = bundle / "voices" / f"{voice}.json"
        onnx_dir = bundle / "onnx"
        if not voice_file.is_file() or not onnx_dir.is_dir():
            raise RuntimeError("BlueV3 model bundle is incomplete")
        log.info("Loading BlueTTS voice %s from %s", voice, MODEL_REPO)
        _model = BlueTTS(onnx_dir=str(onnx_dir), style_json=str(voice_file))
        _model_voice = voice
        return _model


def register_tts_routes(app):
    @app.get("/tts")
    def tts_page():
        return """<!doctype html>
<html lang="he" dir="rtl"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>בדיקת קריינות BlueTTS</title>
<style>
body{font-family:Arial,sans-serif;background:#101827;color:#f4f7fb;margin:0;padding:28px}
main{max-width:760px;margin:auto;background:#1b2940;padding:26px;border-radius:18px}
h1{margin-top:0}textarea,select,button{font:inherit;border-radius:10px;padding:12px;border:1px solid #52627a}
textarea{box-sizing:border-box;width:100%;min-height:130px;background:#0e1726;color:white}
select{background:#0e1726;color:white;margin:8px 0}button{background:#4b82ed;color:white;border:0;cursor:pointer}
audio{width:100%;margin-top:18px}a{color:#9fc2ff}small{color:#b8c5d8}
</style><main><h1>אולפן בדיקת קריינות</h1>
<p>BlueTTS · קריינות בעברית · WAV</p>
<label>מפתח API (אם הוגדר בשרת)</label><br><input id="apiKey" type="password" placeholder="Bearer API key" style="width:100%;box-sizing:border-box;background:#0e1726;color:white;margin:8px 0"><br><label>קול גברי</label><br><select id="voice">
<option>adam</option><option>daniel</option><option>david</option><option>jonathan</option>
<option>ethan</option><option>michael</option><option>ariel</option></select>
<textarea id="text">שלום, זהו מבחן קריינות בעברית באמצעות BlueTTS.</textarea><p>
<button id="go">צור קריינות</button> <span id="status"></span></p>
<audio id="player" controls></audio><p><a id="download" hidden download="blue-tts.wav">הורדת קובץ WAV</a></p>
<small>המודל נטען בפעם הראשונה בלבד ונשמר במטמון הזמני של השירות.</small>
</main><script>
const go=document.getElementById('go'),status=document.getElementById('status');
go.onclick=async()=>{const text=document.getElementById('text').value,voice=document.getElementById('voice').value;
if(!text.trim()){status.textContent='יש להזין טקסט';return}
go.disabled=true;status.textContent='יוצר קריינות… בטעינה הראשונה ייתכן עיכוב';
try{const r=await fetch('/tts/synthesize',{method:'POST',headers:{'Content-Type':'application/json',...(document.getElementById('apiKey').value?{'Authorization':'Bearer '+document.getElementById('apiKey').value}:{})},body:JSON.stringify({text,voice})});
if(!r.ok){const e=await r.json();throw Error(e.error||'שגיאה ביצירת הקריינות')}
const blob=await r.blob(),url=URL.createObjectURL(blob),player=document.getElementById('player'),dl=document.getElementById('download');
player.src=url;dl.href=url;dl.hidden=false;status.textContent='הקריינות מוכנה'}
catch(e){status.textContent=e.message}finally{go.disabled=false}};
</script></html>"""

    @app.get("/tts/health")
    def tts_health():
        return jsonify({
            "status": "ready" if _model is not None else "not_loaded",
            "engine": "BlueTTS BlueV3",
            "model_repo": MODEL_REPO,
            "loaded_voice": _model_voice,
            "voices": sorted(MALE_VOICES),
        })

    @app.get("/tts/voices")
    def tts_voices():
        return jsonify({"male": sorted(MALE_VOICES), "all": sorted(ALL_VOICES)})

    @app.post("/tts/synthesize")
    def tts_synthesize():
        if not API_KEY:
            return jsonify({"error": "מנהל השירות צריך להגדיר BLUE_TTS_API_KEY לפני הפעלת הקריינות"}), 503
        if not _authorized():
            return jsonify({"error": "נדרש מפתח API תקף"}), 401
        payload = request.get_json(silent=True) or {}
        text = str(payload.get("text", "")).strip()
        voice = str(payload.get("voice", "adam")).lower()
        if not text:
            return jsonify({"error": "נא להזין טקסט לקריינות"}), 400
        if len(text) > MAX_TEXT_CHARS:
            return jsonify({"error": f"אורך הטקסט המרבי הוא {MAX_TEXT_CHARS} תווים"}), 413
        if voice not in ALL_VOICES:
            return jsonify({"error": "שם קול לא מוכר", "available_voices": sorted(ALL_VOICES)}), 400

        started = time.perf_counter()
        try:
            engine = _load_tts(voice)
            samples, sample_rate = engine.synthesize(text, lang="he")
            import soundfile as sf
            output = io.BytesIO()
            sf.write(output, samples, sample_rate, format="WAV", subtype="PCM_16")
            output.seek(0)
            elapsed = round(time.perf_counter() - started, 3)
            response = send_file(output, mimetype="audio/wav",
                                 as_attachment=True, download_name=f"bluev3-{voice}.wav")
            response.headers["X-TTS-Engine"] = "BlueTTS-BlueV3"
            response.headers["X-TTS-Voice"] = voice
            response.headers["X-TTS-Elapsed-Seconds"] = str(elapsed)
            response.headers["X-TTS-Sample-Rate"] = str(sample_rate)
            return response
        except Exception as exc:
            log.exception("BlueTTS synthesis failed")
            return jsonify({"error": "יצירת הקריינות נכשלה", "details": str(exc)}), 503
