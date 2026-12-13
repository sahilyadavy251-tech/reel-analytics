package com.sahil.reelanalytics;

/** App ki settings ek jagah. */
final class AppConfig {

    /** Dashboard ka public URL. Badalna ho to yahan badlein. */
    static final String DASHBOARD_URL = "https://reel-analytics.onrender.com/";

    /** Sirf in hosts par hi app ke andar navigate hota hai. */
    static final String[] INTERNAL_HOSTS = {"reel-analytics.onrender.com"};

    static final String PREFS = "reel_analytics_prefs";
    static final String KEY_PASSWORD = "dashboard_password";
    static final String KEY_LAST_LOAD = "last_loaded_at";

    private AppConfig() {}
}
