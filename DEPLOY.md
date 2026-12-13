# DEPLOY — 12 click, bas

Do cheezein sirf aapke account se ho sakti hain, kyunki unme **aapke phone par OTP** aata hai:
Meta (Facebook) developer login, aur hosting login. Baaki sab ready hai — neeche sirf click karna hai.

---

## Step 1 — Meta app (5 minute, ek baar)

1. https://developers.facebook.com → **Log in** (aapka Facebook account, OTP aayega).
2. Top right **My Apps** → **Create App**.
3. **Other** → Next → **Business** → Next.
4. App name: `Reel Analytics` → email → **Create app**.
5. Dashboard me neeche **Add product** → **Instagram** → **Set up**.
6. **API setup with Instagram Login** kholein. Wahan se copy karein:
   - **Instagram app ID**
   - **Instagram app secret** (Show dabayein)
7. Usi page par **OAuth redirect URIs** me add karein:
   ```
   http://localhost:8000/callback
   ```
   (Render deploy ke baad `https://<app>.onrender.com/callback` bhi add karna hai — Step 4.)
8. Left menu **App roles → Roles → Instagram testers → Add people** → apna Instagram username.
9. Instagram app me: **Settings → Apps and websites → Tester invites → Accept**.

> Abhi app Development mode me hai — sirf aap connect kar sakte hain. Personal use ke liye
> yahi kaafi hai, App Review ki zaroorat nahi.

---

## Step 2 — Database (2 minute, free)

1. https://neon.tech → **Sign up** (Google se ek click) → **Create project**.
2. **Connection string** copy karein. Usme `postgresql://` ko badal dein:
   ```
   postgresql+psycopg://user:pass@ep-xxxx.ap-southeast-1.aws.neon.tech/neondb?sslmode=require
   ```
   (Render ka free disk temporary hota hai, isliye DB bahar rakha hai. SQLite bhi chalega,
   par har restart par data ud jayegi.)

---

## Step 3 — Deploy (4 click)

1. Is folder ko GitHub par upload karein (repo public/private koi bhi).
2. https://render.com → **Get Started** → GitHub se sign in.
3. **New +** → **Blueprint** → apna repo chunein → **Apply**.
4. Render poochhega: `IG_APP_ID`, `IG_APP_SECRET`, `DATABASE_URL`, `DASHBOARD_PASSWORD`,
   `PUBLIC_BASE_URL` — Step 1 aur 2 ki values daalein.
   - `DASHBOARD_PASSWORD` = jo bhi password rakhna hai (app isi se khulega)
   - `PUBLIC_BASE_URL` = `https://<app-name>.onrender.com` (deploy ke baad dikhega; baad me
     Environment se edit kar sakte hain)

Deploy 3–5 minute leta hai. URL milega: `https://<app-name>.onrender.com`

---

## Step 4 — Redirect URI wapas Meta me daalein

Meta dashboard → Instagram → **API setup with Instagram Login** → **OAuth redirect URIs**:
```
https://<app-name>.onrender.com/callback
```
Save. (Yeh exact match hona chahiye, warna `redirect_uri mismatch` aayega.)

---

## Step 5 — Connect

1. `https://<app-name>.onrender.com` kholein → username/password (DASHBOARD_PASSWORD).
2. **Connect with Instagram** → Instagram login → **Allow**.
3. Wapas aate hi pehla sync chalega. Reels insights me 48 ghante tak delay ho sakta hai.
4. Phone me APK kholein → wahi URL + password daalein → done.

---

## Step 6 — Roz automatic

- App ke andar scheduler roz **6:15 IST** par sync karta hai (jab tak app jaga hua hai).
- Render free 15 min me so jaata hai, isliye GitHub Actions cron lagayein:
  1. GitHub repo → **Settings → Secrets and variables → Actions** → do secrets:
     - `APP_URL` = `https://<app-name>.onrender.com`
     - `SYNC_SECRET` = Render ke Environment me jo `SYNC_SECRET` auto-generate hua, wahi copy karein
  2. Repo → **Actions** → *daily-instagram-sync* → **Run workflow** se ek baar test karein.
  3. Uske baad roz 06:00 IST par apne aap.

---

## Kaam nahi kar raha? (dashboard par error dikhega)

| Message | Fix |
|---|---|
| `redirect_uri mismatch` | Step 4 dobara — exact URL, http/https aur trailing slash dhyan se |
| `Insufficient developer role` | Step 1 ke 8–9 point (Instagram tester + accept) |
| `IG_APP_ID / IG_APP_SECRET .env me set karein` | Render → Environment me values daalein, redeploy |
| `Invalid metric` / khaali insights | Reel naya hai, 48 ghante baad aayega |
| App khulti hai par "0 followers" | Sync nahi chala — **Ab sync karein** dabayein |

---

## Agar aapke app me "API setup with Unified login" dikhta hai

Naye apps me Meta ne Instagram Login band kar diya hai, isliye Unified Login hi milta hai.
Iske liye:

1. **1. Configure your app** → **Create new configuration** → **Edit permissions** me
   `instagram_manage_insights` add karein → **Use this configuration**.
2. **Redirect URL** me `https://<app>.onrender.com/callback` daal kar **Save** → **Login URL** copy karein
   (usme `config_id=...` hota hai → `.env` me `FB_CONFIG_ID`).
3. **2. Generate access tokens** → **Add account** → Instagram Tester role → Instagram (browser) me
   invite accept → dashboard refresh → **Generate token** → login (Facebook ya Instagram) →
   business portfolio + Instagram account share → token copy.
4. `.env` / Render me:

| Key | Value |
|---|---|
| `IG_ACCESS_TOKEN` | Generate token se mila token (system-user token, expiry: never) |
| `IG_LOGIN_MODE` | `facebook` |
| `IG_HOST` | `graph.facebook.com` |
| `FB_CONFIG_ID` | Login URL ka config_id (Connect button ke liye) |
| `IG_USER_ID` | khaali chhod dein — app khud `me/assigned_instagram_accounts` se dhoond leti hai |

5. Token apne business portfolio ka hota hai, kisi ek insaan ka nahi — isliye woh chalta rehta hai.
   App remove karne ya account doosre portfolio me shift karne par band ho jata hai; tab dobara connect karein.
