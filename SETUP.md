# SETUP — zero se connect tak

Isme wahi steps hain jo kisi bhi "Connect Instagram" wale app ke peeche hote hain.
Time: pehli baar lagbhag 30–40 minute (Meta ka dashboard dheema hota hai, chai bana lein).

---

## 0. Shart (yeh pehle check karein)

- Instagram account **Creator** ya **Business** ho — aapka Creator hai, theek hai.
- Ek Facebook account chahiye (Meta developer app banane ke liye). Instagram se login karke bhi
  developer account ban sakta hai, par Facebook account sabse aasan hai.

---

## 1. Meta developer app banayein

1. https://developers.facebook.com → right top **My Apps** → **Create App**.
2. Use case: **Other** → Next. App type: **Business** → Next.
3. App name (jaise `Sahil Reel Analytics`), contact email → **Create app**.
4. App Dashboard me **Add product** → **Instagram** → **Set up**.
5. Do raste milenge:

   | Rasta | Kya chahiye | Is app me setting |
   |---|---|---|
   | **API setup with Instagram Login** (Business Login for Instagram) | sirf Instagram account, Facebook Page ki zarurat nahi | `IG_LOGIN_MODE=instagram` |
   | **API setup with Unified Login** | business portfolio + Instagram account share | `IG_LOGIN_MODE=facebook` |

   Meta naye apps ke liye Unified Login push karta hai; dono is app me support hain.
   Jo aapke dashboard me dikh raha ho, wahi chunein.

6. **Credentials copy karein:**
   - Instagram Login: `Instagram app ID` + `Instagram app secret` (yeh Facebook app ID se alag hote hain).
   - Unified Login: `App ID` + `App secret` + Business Login configuration ka `config_id`.
7. **OAuth redirect URI** add karein (bilkul exact match hona chahiye, trailing slash bhi):
   ```
   http://localhost:8000/callback
   https://<aapka-app>.onrender.com/callback
   ```
   Local test ke liye pehla, deploy ke baad doosra. (Unified Login me yeh "Valid OAuth Redirect URIs"
   me jaata hai.)

---

## 2. Apna account tester banao (jab tak app Review na ho)

App abhi **Development mode** me hai. Sirf woh log connect kar sakte hain jinhe aap role dete hain —
aapke personal use ke liye yeh bilkul kaafi hai.

1. App Dashboard → **App roles** → **Roles** → **Instagram testers** → **Add people** → apna username.
2. Instagram app me: **Settings → Apps and websites → Tester invites** → accept karein.
3. Unified Login use kar rahe hain to: **App roles → Roles** me apna Facebook account bhi
   admin/tester hona chahiye, aur Instagram account business portfolio se share hua ho.

---

## 3. `.env` bharein

```bash
cp .env.example .env
```

| Variable | Kya daalein |
|---|---|
| `IG_APP_ID` | Instagram app ID (ya Unified Login me App ID) |
| `IG_APP_SECRET` | app secret |
| `IG_LOGIN_MODE` | `instagram` ya `facebook` |
| `IG_HOST` | `graph.instagram.com` (instagram mode) / `graph.facebook.com` (facebook mode) |
| `PUBLIC_BASE_URL` | deploy ke baad app ka URL; local par khaali chhod dein |
| `DASHBOARD_PASSWORD` | dashboard ka basic-auth password |
| `SYNC_SECRET` | lamba random string — cron isi se `/sync` call karta hai |
| `MOCK` | `0` (live ke liye) |

`SYNC_SECRET` banane ke liye: `python -c "import secrets;print(secrets.token_urlsafe(32))"`

---

## 4. Local par chalao aur connect karein

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
uvicorn app.main:app --reload
```

1. http://localhost:8000 → **Connect with Instagram**.
2. Instagram login → permission screen par **Allow** (do permissions maange jayenge:
   `instagram_business_basic` + `instagram_business_manage_insights`).
3. Wapas app par aayenge, token save hoga, pehla sync chalu ho jayega.
4. Dashboard par reels dikhne lagenge. Naya reel ho to **Ab sync karein** dabayein.

Token kahan rehta hai: database ki `token_store` table me (60 din wala long-lived token),
aur 7 din bache hone par app khud refresh kar leta hai.

---

## 5. Free hosting (Render + Neon)

Render ka free web service ka disk temporary hota hai — restart par SQLite ud jayegi.
Isliye database bahar rakhein:

1. **Neon** (https://neon.tech) par free Postgres banayein → connection string copy karein.
2. `DATABASE_URL` me woh string daalein, aage `postgresql+psycopg://` likh kar
   (jaise `postgresql+psycopg://user:pass@host/db?sslmode=require`).
3. **Render** (https://render.com) → New → **Web Service** → apna GitHub repo connect karein.
   - Build: `pip install -r requirements.txt`
   - Start: `uvicorn app.main:app --host 0.0.0.0 --port $PORT` (Procfile me already hai)
4. Render → Environment me `.env` ki saari values daalein, aur `PUBLIC_BASE_URL=https://<app>.onrender.com`.
5. Meta dashboard me redirect URI `https://<app>.onrender.com/callback` add karein.
6. Deploy ke baad site kholein → Connect → done.

> Free plan 15 min inactivity ke baad sota hai. Isliye daily sync ke liye neeche wala
> GitHub Actions cron use karein (woh app ko jagaa kar `/sync` hit karta hai).

---

## 6. Roz automatic update

**Rasta A — app ke andar scheduler (default on):** `ENABLE_SCHEDULER=1`, `SYNC_HOUR=6`,
`SYNC_TZ=Asia/Kolkata`. App jab tak jagta hai, roz 6:15 IST par sync chalta hai.

**Rasta B — GitHub Actions (recommended, free aur reliable):**
1. Repo → Settings → Secrets and variables → Actions → do secrets:
   `APP_URL` = `https://<app>.onrender.com`, `SYNC_SECRET` = `.env` wala hi.
2. `.github/workflows/daily-sync.yml` already repo me hai — roz 06:00 IST par chalta hai.
3. Manual test: repo → Actions → *daily-instagram-sync* → **Run workflow**.

---

## 7. App Review kab chahiye?

| Kaun use karega | Kya chahiye |
|---|---|
| Sirf aap | Development mode + apna account tester role. Bas. |
| Aapke dost / clients bhi | App Review se **Advanced Access** for `instagram_business_manage_insights` (+ privacy policy URL, screencast, business verification) |
| Play Store par public app | App Review + Meta Platform Terms + Play Store ki apni review |

Aapka case (personal tool) pehla hai — isliye koi App Review nahi chahiye. Par app ko public
karne ka plan ho to review se pehle mat karein, warna API block ho jayega.

---

## 8. Play Store ka sawal

Yeh web app hai — phone pe Chrome → menu → **Add to Home screen** se ek app jaisa icon ban jaata hai
(offline icon, full screen, wahi connect button). Play Store listing ke liye Android wrapper
(Capacitor) + Play Console account ($25 one-time) + Meta ki review chahiye hoti hai; UI aur logic
wahi rahega, sirf packaging badlegi. Pehle web version chala kar dekh lein, phir zarurat pade to
wrapper add kar sakte hain.

---

## 9. Troubleshooting

| Error / problem | Matlab | Fix |
|---|---|---|
| `redirect_uri mismatch` | Meta me registered URI code se match nahi | Dashboard me exact URI add karein (http vs https, slash) |
| `(#190) access token expired` | token purana | `/connect` dobara; ya refresh token job chalao |
| `(#100) invalid metric` | us reel par woh metric nahi hai (purana reel ya ad) | app khud per-metric fallback karta hai; dashboard `—` dikhayega |
| `Insufficient developer role` | account tester nahi hai | Step 2 dobara |
| Insights khaali | 48 ghante ka delay, ya reel bahut naya hai | agle din sync |
| `(#200) permissions error` | permission deny hua | Disconnect → Connect → Allow |
| `IG_APP_ID / IG_APP_SECRET .env me set karein` | .env load nahi hua | `.env` root me rakhein, app restart karein |
| Dashboard blank | JS band ya data khaali | `/health` aur `/api/dashboard` check karein |

---

## 10. Security checklist

- `.env` kabhi git me commit na karein (`.gitignore` me already hai).
- `DASHBOARD_PASSWORD` set rakhein — warna URL khula dashboard hai.
- `SYNC_SECRET` lamba rakhein; `/sync?token=...` sirf cron ke liye.
- Token database me plain text me hai — apna hi DB hai, par public DB backup share na karein.
- Disconnect karte hi token delete ho jaata hai; Instagram app → Apps and websites se bhi
  access hata sakte hain.
