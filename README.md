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
