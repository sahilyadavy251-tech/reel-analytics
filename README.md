# Reel Analytics — apna Instagram Reels dashboard

Ek chhota, self-hosted tool jo aapke **apne** Instagram (Business/Creator) account se official
Instagram Graph API ke through data laata hai aur har reel ka analytics + comparison dikhata hai —
wahi cheezein jo paid apps dikhate hain, par data aapke paas rehta hai.

**Connect with Instagram** button → Instagram ka login → permission screen → connected.
Wahi OAuth flow jo Play Store wale analytics apps use karte hain. Password app ke paas nahi aata.

## Kya milta hai

- **Har reel ki analytics:** views, reach, likes, comments, shares, saves, engagement rate,
  average watch time, total watch time, skip rate (pehle 3 second me kitne log bhaage).
- **Comparison (paid-app style, aapke hi data se):** har reel vs aapka median ("+240%"),
  percentile rank ("top 4%"), verdict badge (outlier / strong / normal / weak),
  save rate & share rate, reach as % of followers.
- **Charts:** last 20 reels ke views (median line ke saath) + hook-vs-retention scatter
  (skip rate vs watch time).
- **Auto observations:** "hook kamzor hai", "saves kam hain", "pichhle 7 din views +38%",
  best posting day — sab aapke numbers se nikalkar.
- **Roz subah automatic sync** (APScheduler, default 6:15 IST) + GitHub Actions fallback.
- **History:** har reel ka daily snapshot, isliye purane reels ka growth bhi dikhta hai.
- **JSON API:** `/api/dashboard`, `/api/reels` — apne bot ya sheet me use kar sakte hain.

## 3 command me chalao (demo data ke saath)

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
MOCK=1 uvicorn app.main:app --reload
```

Kholein: http://localhost:8000 — demo reels ke saath poora dashboard dikhega.
Live data ke liye `SETUP.md` follow karein (Meta app banana padta hai).

## Live chalane ke liye

```bash
cp .env.example .env     # IG_APP_ID, IG_APP_SECRET, DASHBOARD_PASSWORD bhar dein
uvicorn app.main:app --reload
```

Phir browser me `http://localhost:8000` → **Connect with Instagram** → permission → done.
Pura step-by-step (Meta app, redirect URI, tester role, free hosting, daily cron): **SETUP.md**.

## Structure

```
app/
  main.py        FastAPI routes: dashboard, /connect, /callback, /sync, /api/*
  oauth.py       Instagram/Facebook OAuth: authorize URL + code → token exchange
  ig_client.py   Graph API calls (media list, reel insights, account insights, token refresh)
  sync.py        ek sync = profile + media + per-reel insights + account daily
  analytics.py   comparison logic: median, percentile, rates, observations
  models.py      SQLite tables (media, media_snapshot, account_daily, token_store, sync_log)
  mock.py        demo data generator
  selftest.py    smoke test (page + maths + connect redirect)
```

## Data ke baare me honest baatein

- Sirf **official API** use hoti hai. Scraping nahi, koi private endpoint nahi.
- Sirf **Business ya Creator** account connect hota hai. Personal account ke liye Meta ne
  consumer API band kar diya hai (Basic Display API, Dec 2024).
- Reels insights me **48 ghante tak delay** ho sakta hai; jo metric available nahi hota woh
  `0` nahi, khaali aata hai — dashboard usse `—` dikhata hai.
- **Comparison logic is app ka apna hai.** Meta "vs median" ya "top %" nahi deta; yeh aapke
  apne reels ke history se calculate hota hai. Paid tools bhi yahi karte hain.
- Ad/boosted numbers (`total_views`, `total_likes`) sirf Facebook Login flavour me milte hain.

## Tested kya hai

- Dashboard render, saara maths, charts, sort, connect redirect — demo data par test kiya gaya
  (`python -m app.selftest`).
- Live API calls Meta ke documented endpoints aur response shapes par likhe gaye hain, par yahan
  aapke credentials na hone ki wajah se real account par run nahi hue. Pehle `MOCK=1` se UI dekh
  lein, phir `SETUP.md` ke hisaab se token daal kar `/sync` chalayein — error seedha dashboard
  par dikhega, to debug karna aasan hai.
