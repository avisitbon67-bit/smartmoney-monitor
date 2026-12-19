# העלאה ל-App Store ול-Google Play

## מה כבר מוכן בקוד

- **אפליקציה לטלפון** (בתיקייה `mobile/`, נבנתה עם Capacitor). זו מעטפת שמציגה את האפליקציה הקיימת, ולכן כל שינוי שעולה לאתר מופיע בה מיד, בלי לשלוח גרסה חדשה לחנויות. שולחים גרסה חדשה לחנות רק כשמשנים משהו במעטפת עצמה, למשל האייקון או השם.
- **התראות לטלפון** דרך Firebase Cloud Messaging, אותו שירות לאנדרואיד ולאייפון. הבוט שולח אותן לפי אותם כללים של ההתראות בדפדפן.
- **בנייה בענן:**
  - Build Android app: בונה APK שאפשר להתקין ישירות בטלפון אנדרואיד. אחרי שיוצרים מפתח חתימה, הוא בונה גם קובץ ‎.aab ל-Google Play.
  - Build iPhone app: בודק שהאפליקציה לאייפון נבנית, על מחשב Mac של GitHub. לכן לא צריך Mac משלך.
- **מחיקת חשבון מתוך האפליקציה:** חובה בשתי החנויות. נמצאת במסך "חשבון".
- **גישה לבודקים:** הפעולה Grant testers נותנת מסלול פרו בחינם לרשימת מיילים, כלומר כל המדורים פתוחים חוץ מהקורס. היא לא נוגעת במי שמשלם באמת.

## מה אתה עושה, לפי הסדר

### 1. Supabase: הפעלת מחיקת החשבון (פעם אחת)
1. ב-GitHub, פותחים את הקובץ `supabase/migrations/20261220000000_delete_account.sql`, לוחצים Raw ומעתיקים את כל התוכן.
2. ב-Supabase: **SQL Editor** ← New query ← מדביקים ← **Run**.

### 2. Firebase: התראות לטלפון (חינם)
1. נכנסים ל-[console.firebase.google.com](https://console.firebase.google.com) ולוחצים **Create a project**. השם: Lords Alerts. את Google Analytics אפשר לכבות.
2. **אנדרואיד:** לוחצים Add app ← Android. בשדה Package name כותבים בדיוק `com.lordinvesting.alerts`, ואז מורידים את הקובץ `google-services.json`.
3. **אייפון:** לוחצים Add app ← iOS. בשדה Bundle ID כותבים בדיוק `com.lordinvesting.alerts`, ואז מורידים את הקובץ `GoogleService-Info.plist`.
4. **מפתח שירות לבוט:** Project settings ← Service accounts ← **Generate new private key**. יורד קובץ JSON.
5. ב-GitHub, בריפו: Settings ← Secrets and variables ← Actions ← New repository secret. יוצרים שלושה סודות, וכל אחד מקבל את כל התוכן של הקובץ שלו:
   - `GOOGLE_SERVICES_JSON`
   - `GOOGLE_SERVICE_INFO_PLIST`
   - `FIREBASE_SERVICE_ACCOUNT`

   את הקבצים האלה לא שולחים בשיחה ולא מצלמים.
6. **אחרי שיש חשבון אפל:** ב-Apple Developer נכנסים ל-Keys, יוצרים מפתח עם Apple Push Notifications service, ומעלים אותו ל-Firebase: Project settings ← Cloud Messaging ← Apple app configuration.

### 3. Google Play
1. פותחים חשבון מפתח פרטי ב-[play.google.com/console](https://play.google.com/console). התשלום הוא 25 דולר פעם אחת, וצריך לאמת זהות.
2. ב-GitHub: Actions ← **Create Android signing key** ← Run workflow, וכותבים `YES`. מריצים את זה **פעם אחת בלבד**.
3. Actions ← **Build Android app** ← Run workflow. בסוף הריצה, בתחתית הדף, מורידים את הקובץ `LordsAlerts-google-play-aab`.
4. ב-Play Console: Create app ← השם Lord's Alerts ← עברית ← App ← Free. אחרי זה ממלאים את הטקסטים שבהמשך המסמך.
5. Testing ← **Closed testing** ← יוצרים track חדש, מעלים את קובץ ה-‎.aab ומוסיפים את ה-Gmail של הבודקים.
6. כל בודק נרשם באפליקציה עם אותו מייל. אחרי זה ב-GitHub: Actions ← **Grant testers** ← מדביקים את המיילים ← grant.
7. אחרי 14 יום עם 12 בודקים לפחות, מבקשים ב-Play Console גישה ל-Production.

### 4. App Store
1. פותחים חשבון Apple Developer פרטי ב-[developer.apple.com](https://developer.apple.com). התשלום הוא 99 דולר לשנה.
2. כשהחשבון פעיל, Claude מוסיף לבנייה חתימה והעלאה ל-TestFlight. בשביל זה צריך מפתח App Store Connect API, ששומרים כסוד ב-GitHub.
3. לבודק של אפל נותנים משתמש דמו: נרשמים באפליקציה עם מייל ייעודי, ואז מריצים Grant testers על המייל הזה.

### 5. עוד לא הוחלט: תשלום בתוך האפליקציות
גוגל ואפל דורשות להשתמש במערכת התשלומים שלהן כשמוכרים מנוי בתוך האפליקציה. צריך להחליט איך גובים לפני שמגישים לבדיקה.

## טקסטים לחנויות (טיוטה)

**שם:** Lord's Alerts

**תיאור קצר** (Google Play, עד 80 תווים):
מעקב אחרי בעלי עניין, מוסדיים ואופציות חריגות בשוק האמריקאי, בעברית

**תיאור מלא:**
Lord's Alerts עוקבת אחרי מה שהשחקנים הגדולים בשוק האמריקאי מדווחים, ומציגה את זה בעברית ובצורה ברורה.

מה יש באפליקציה:
• בעלי עניין: קניות ומכירות של מנהלים ודירקטורים, מדיווחי Form 4 ב-SEC.
• מוסדיים: שינויים בהחזקות של קרנות גדולות (13F) ודיווחים על החזקה מעל 5% (13D/13G).
• אופציות חריגות: עסקאות גדולות במיוחד, ושוורים מול דובים לפי סקטור.
• יומן כלכלי: האירועים הכלכליים של השבוע בארה"ב, בשעון ישראל, עם מידת ההשפעה.
• שווקים: מדדים, חוזים עתידיים וסקטורים.
• ניתוח טכני ופונדמנטלי, חדשות, ניתוחים וסרטונים.
• התיק שלי והתראות לטלפון על מה שחשוב לך.

כל הנתונים מגיעים ממקורות ציבוריים. המידע באפליקציה הוא מידע כללי, ואינו ייעוץ השקעות או המלצה לקנות או למכור.

**קטגוריה:** Finance (פיננסים)

**מילות מפתח** (App Store, עד 100 תווים):
בורסה,מניות,וול סטריט,בעלי עניין,אופציות,SEC,13F,התראות,יומן כלכלי,שוק ההון

**דירוג גיל:** אין תוכן בעייתי. מסמנים "No" בכל השאלות.

**שאלון הפרטיות** (Google Data safety ו-Apple App Privacy):
- **נאסף:**
  - שם, אימייל וטלפון: לניהול החשבון.
  - רשימת "התיק שלי": לתפקוד האפליקציה.
  - מזהה מכשיר להתראות.
  - היסטוריית רכישות: מצב המנוי.
- **לא נאסף:** מיקום, אנשי קשר או מעקב פרסומי.
- **שיתוף ומכירה:** הנתונים לא נמכרים ולא משותפים לפרסום.
- **אבטחה:** הנתונים מוצפנים בדרך.
- **מחיקה:** המשתמש יכול למחוק את החשבון מתוך האפליקציה.

**הערות לבודק** (App Review notes):
The app shows public SEC filings (Form 4, 13F, 13D/13G), unusual options activity and a US economic calendar, in Hebrew. Demo account: <email> / <password>. It has the Pro plan, so every section is open. The course section shows the lesson list only; lesson playback is not part of this app. Account deletion: Account tab, then "מחיקת החשבון".
