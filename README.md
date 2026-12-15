# Hebrew Speech Recognition API

שירות תמלול עברית המבוסס על `SpeechRecognition` ו-Google Web Speech recognition, עם השהיית שקט בתחילת/סוף ההקלטה והתאמת מילים באמצעות RapidFuzz.

## נקודות חשובות
- שפה: `he-IL`.
- הוספת שניית שקט כברירת מחדל בתחילת ההקלטה ובסופה.
- התאמת מילה לרשימת מונחים מוגדרת מראש (סף ברירת מחדל 80).
- תמיכה בהעלאת קובץ ובקבלת קובץ מכתובת HTTPS.
- אין צורך במפתח API בקוד. השירות של Google שבו משתמשת ספריית SpeechRecognition הוא שירות רשת חיצוני, ללא התחייבות לזמינות או למכסה; אין להתייחס אליו כאל API רשמי או SLA.
- יש להתקין FFmpeg; ה-Dockerfile עושה זאת.

## הרצה מקומית
```bash
python -m venv .venv
# Windows: .venv\Scripts\activate
# Linux/macOS: source .venv/bin/activate
pip install -r requirements.txt
python app.py
```
נדרש FFmpeg מותקן ונגיש ב-PATH.

## API
### העלאת קובץ
`POST /transcribe` עם multipart/form-data ושדה קובץ בשם `file`.

### כתובת קובץ
`GET /upload_audio?file_url=https://example.org/audio.wav`

כתובות HTTPS בלבד. מומלץ להגדיר `AUDIO_URL_ALLOWED_HOSTS` לרשימת שרתי שמע מהימנים. קיימת הגנה בסיסית מפני גישה לכתובות IP פרטיות.

### בדיקת תקינות
`GET /health`

## דוגמת תגובה
```json
{
  "recognized_text": "ירושלים",
  "matched_word": "ירושלים",
  "match_score": 100.0,
  "language": "he-IL",
  "silence_added_ms": 1000,
  "keywords_enabled": true
}
```

## משתני סביבה
- `KEYWORDS`: רשימת מילים מופרדת בפסיקים.
- `MATCH_THRESHOLD`: סף התאמה 0–100.
- `SILENCE_MS`: משך השקט בכל צד במילישניות.
- `MAX_UPLOAD_MB`: גודל קובץ מרבי.
- `AUDIO_URL_ALLOWED_HOSTS`: שמות מארחים מורשים מופרדים בפסיקים.
- `PORT`: פורט השרת.

## פריסה ב-Render
יש לחבר את מאגר GitHub ל-Render ולבחור Docker. ניתן גם להשתמש ב-Blueprint דרך `render.yaml`. השירות מוגדר כברירת מחדל בתוכנית Free; שירות חינמי עשוי להיכנס למצב שינה ולהיות מוגבל במשאבים.

## שימוש בימות המשיח
אפשר לקרוא ל-`/upload_audio` עם `file_url` שמצביע לקובץ שמע HTTPS נגיש. יש לוודא שהשרת שמארח את קובץ השמע נמצא ברשימת `AUDIO_URL_ALLOWED_HOSTS`, או להשאיר אותה ריקה ולהסתמך על חסימת כתובות פרטיות. מומלץ להגביל את הגישה לשירות באמצעות שכבת אימות לפני שימוש ציבורי.


## Hebrew text-to-speech (BlueTTS BlueV3)

The existing speech-recognition API remains available. This branch also adds a lazy-loaded Hebrew TTS module in the same Flask service.

- Open the browser test page at `/tts`.
- Check engine status at `/tts/health`.
- List available voices at `/tts/voices`.
- Generate a WAV file with `POST /tts/synthesize` and JSON body:
  `{"text":"שלום, זהו מבחן קריינות בעברית.","voice":"adam"}`.
- Male voices: `adam`, `daniel`, `david`, `jonathan`, `ethan`, `michael`, `ariel`.
- Optional protection: set the Render environment variable `BLUE_TTS_API_KEY`; then send `Authorization: Bearer <key>` on synthesis requests.

The model bundle is downloaded from Hugging Face on the first synthesis request and cached in the service's temporary directory. The first request can take considerably longer than later requests. Temporary storage can be cleared when the service restarts or redeploys.

The service uses Python 3.12 and the `blue-onnx` package. The original transcription routes are unchanged.

**Model and voice terms:** review the BlueTTS repository and the model bundle's license/attribution files before redistribution or commercial use. BlueTTS code is MIT-licensed; bundled voice assets and model components may carry separate terms. See https://github.com/maxmelichov/BlueTTS and https://huggingface.co/notmax123/BlueV3-onnx.
