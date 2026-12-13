package com.sahil.reelanalytics;

import android.annotation.SuppressLint;
import android.app.Activity;
import android.app.AlertDialog;
import android.content.Intent;
import android.content.SharedPreferences;
import android.graphics.Color;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.text.InputType;
import android.view.View;
import android.webkit.HttpAuthHandler;
import android.webkit.WebResourceError;
import android.webkit.WebResourceRequest;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.Button;
import android.widget.EditText;
import android.widget.FrameLayout;
import android.widget.LinearLayout;
import android.widget.TextView;

import androidx.swiperefreshlayout.widget.SwipeRefreshLayout;
import androidx.webkit.WebSettingsCompat;
import androidx.webkit.WebViewFeature;

/**
 * Dashboard ko ek premium shell me kholta hai: pull-to-refresh, offline
 * screen, password dialog (Basic auth) aur external links browser me.
 */
public class MainActivity extends Activity {

    private WebView web;
    private SwipeRefreshLayout refresh;
    private LinearLayout errorView;
    private TextView errorText;
    private SharedPreferences prefs;
    private boolean authPromptOpen = false;

    @SuppressLint("SetJavaScriptEnabled")
    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        setContentView(R.layout.activity_main);
        prefs = getSharedPreferences(AppConfig.PREFS, MODE_PRIVATE);

        web = findViewById(R.id.web);
        refresh = findViewById(R.id.refresh);
        errorView = findViewById(R.id.error_view);
        errorText = findViewById(R.id.error_text);
        Button retry = findViewById(R.id.retry);

        WebSettings settings = web.getSettings();
        settings.setJavaScriptEnabled(true);
        settings.setDomStorageEnabled(true);
        settings.setDatabaseEnabled(true);
        settings.setLoadWithOverviewMode(true);
        settings.setUseWideViewPort(true);
        settings.setSupportZoom(false);
        settings.setBuiltInZoomControls(false);
        settings.setMediaPlaybackRequiresUserGesture(true);
        settings.setCacheMode(WebSettings.LOAD_DEFAULT);
        settings.setUserAgentString(settings.getUserAgentString() + " ReelAnalyticsApp/2.0");

        // Page khud light/dark support karta hai - WebView ko system theme
        // follow karne do, force-invert mat karo.
        if (WebViewFeature.isFeatureSupported(WebViewFeature.ALGORITHMIC_DARKENING)) {
            WebSettingsCompat.setAlgorithmicDarkeningAllowed(settings, false);
        }
        if (WebViewFeature.isFeatureSupported(WebViewFeature.FORCE_DARK)) {
            WebSettingsCompat.setForceDark(settings, WebSettingsCompat.FORCE_DARK_OFF);
        }

        web.setBackgroundColor(Color.TRANSPARENT);
        web.setOverScrollMode(View.OVER_SCROLL_NEVER);
        web.setWebViewClient(new DashboardClient());

        // Page apne andar scroll karta hai (bottom tabs ke liye), isliye
        // SwipeRefreshLayout ko pata nahi chalta ki page top par hai ya nahi -
        // wo har halke drag par refresh kar deta tha. Pull-to-refresh ab page
        // ke andar JS se hota hai, sirf jab sach me top par ho.
        refresh.setEnabled(false);

        retry.setOnClickListener(v -> {
            errorView.setVisibility(View.GONE);
            web.reload();
        });

        if (savedInstanceState != null) {
            web.restoreState(savedInstanceState);
        } else {
            web.loadUrl(AppConfig.DASHBOARD_URL);
        }
    }

    @Override
    protected void onSaveInstanceState(Bundle outState) {
        super.onSaveInstanceState(outState);
        web.saveState(outState);
    }

    @Override
    public void onBackPressed() {
        if (web.canGoBack()) {
            web.goBack();
        } else {
            super.onBackPressed();
        }
    }

    private boolean isInternal(Uri uri) {
        String host = uri.getHost();
        if (host == null) return false;
        for (String allowed : AppConfig.INTERNAL_HOSTS) {
            if (host.equals(allowed) || host.endsWith("." + allowed)) return true;
        }
        return false;
    }

    private void openExternally(Uri uri) {
        try {
            startActivity(new Intent(Intent.ACTION_VIEW, uri));
        } catch (Exception ignored) {
            // koi browser nahi - chup-chaap ignore
        }
    }

    private void showError(String message) {
        errorText.setText(message);
        errorView.setVisibility(View.VISIBLE);
        refresh.setRefreshing(false);
    }

    /** 401 par dashboard ka password poochta hai, yaad rakhta hai. */
    private void askPassword(HttpAuthHandler handler) {
        String saved = prefs.getString(AppConfig.KEY_PASSWORD, null);
        if (saved != null && !authPromptOpen) {
            handler.proceed("dashboard", saved);
            return;
        }
        if (authPromptOpen) {
            handler.cancel();
            return;
        }
        authPromptOpen = true;

        EditText input = new EditText(this);
        input.setInputType(InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_VARIATION_PASSWORD);
        input.setHint("Dashboard password");
        int pad = Math.round(20 * getResources().getDisplayMetrics().density);
        FrameLayout box = new FrameLayout(this);
        box.setPadding(pad, pad / 2, pad, 0);
        box.addView(input);

        new AlertDialog.Builder(this)
            .setTitle("Password chahiye")
            .setMessage("Ye dashboard password se protected hai.")
            .setView(box)
            .setCancelable(false)
            .setPositiveButton("Kholein", (dialog, which) -> {
                String value = input.getText().toString();
                prefs.edit().putString(AppConfig.KEY_PASSWORD, value).apply();
                authPromptOpen = false;
                handler.proceed("dashboard", value);
            })
            .setNegativeButton("Cancel", (dialog, which) -> {
                authPromptOpen = false;
                handler.cancel();
            })
            .show();
    }

    private class DashboardClient extends WebViewClient {

        @Override
        public boolean shouldOverrideUrlLoading(WebView view, WebResourceRequest request) {
            Uri uri = request.getUrl();
            if (isInternal(uri)) return false;
            openExternally(uri);
            return true;
        }

        @Override
        public void onPageFinished(WebView view, String url) {
            refresh.setRefreshing(false);
            errorView.setVisibility(View.GONE);
            prefs.edit().putLong(AppConfig.KEY_LAST_LOAD, System.currentTimeMillis()).apply();
        }

        @Override
        public void onReceivedHttpAuthRequest(WebView view, HttpAuthHandler handler,
                                              String host, String realm) {
            askPassword(handler);
        }

        @Override
        public void onReceivedError(WebView view, WebResourceRequest request,
                                    WebResourceError error) {
            if (request.isForMainFrame()) {
                String hint = Build.VERSION.SDK_INT >= 23 && error.getDescription() != null
                    ? error.getDescription().toString()
                    : "Network error";
                showError("Dashboard khul nahi raha.\n" + hint +
                    "\n\nRender ka free plan 30-60 second leta hai - Retry dabayein.");
            }
        }
    }
}
