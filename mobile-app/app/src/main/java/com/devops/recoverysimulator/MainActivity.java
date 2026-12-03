package com.devops.recoverysimulator;

import android.annotation.SuppressLint;
import android.content.Context;
import android.content.SharedPreferences;
import android.graphics.Bitmap;
import android.graphics.Color;
import android.graphics.drawable.GradientDrawable;
import android.net.ConnectivityManager;
import android.net.NetworkInfo;
import android.os.Bundle;
import android.view.LayoutInflater;
import android.view.View;
import android.webkit.WebChromeClient;
import android.webkit.WebResourceError;
import android.webkit.WebResourceRequest;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.Button;
import android.widget.EditText;
import android.widget.ImageView;
import android.widget.LinearLayout;
import android.widget.ProgressBar;
import android.widget.TextView;
import android.widget.Toast;

import androidx.activity.OnBackPressedCallback;
import androidx.appcompat.app.AlertDialog;
import androidx.appcompat.app.AppCompatActivity;
import androidx.swiperefreshlayout.widget.SwipeRefreshLayout;

public class MainActivity extends AppCompatActivity {

    private static final String PREFS_NAME = "DevOpsRecoveryPrefs";
    private static final String KEY_SERVER_URL = "server_url";
    private static final String DEFAULT_URL = "http://10.7.5.46:8000";
    private static final String EMULATOR_URL = "http://10.0.2.2:8000";

    private WebView webView;
    private SwipeRefreshLayout swipeRefresh;
    private ProgressBar progressBar;
    private LinearLayout errorOverlay;
    private TextView errorServerUrl;
    private View statusIndicator;
    private SharedPreferences prefs;

    private boolean hasError = false;

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        setContentView(R.layout.activity_main);

        prefs = getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE);

        initViews();
        setupWebView();
        setupEventListeners();

        loadCurrentServer();

        getOnBackPressedDispatcher().addCallback(this, new OnBackPressedCallback(true) {
            @Override
            public void handleOnBackPressed() {
                if (webView != null && webView.canGoBack()) {
                    webView.goBack();
                } else {
                    finish();
                }
            }
        });
    }

    private void initViews() {
        webView = findViewById(R.id.webView);
        swipeRefresh = findViewById(R.id.swipeRefresh);
        progressBar = findViewById(R.id.progressBar);
        errorOverlay = findViewById(R.id.errorOverlay);
        errorServerUrl = findViewById(R.id.errorServerUrl);
        statusIndicator = findViewById(R.id.statusIndicator);

        ImageView btnRefresh = findViewById(R.id.btnRefresh);
        ImageView btnSettings = findViewById(R.id.btnSettings);
        Button btnRetry = findViewById(R.id.btnRetry);
        Button btnConfigServer = findViewById(R.id.btnConfigServer);

        swipeRefresh.setColorSchemeColors(Color.parseColor("#00f0ff"), Color.parseColor("#10b981"));
        swipeRefresh.setProgressBackgroundColorSchemeColor(Color.parseColor("#111a2e"));

        btnRefresh.setOnClickListener(v -> reloadCurrentPage());
        btnSettings.setOnClickListener(v -> showServerSettingsDialog());
        btnRetry.setOnClickListener(v -> reloadCurrentPage());
        btnConfigServer.setOnClickListener(v -> showServerSettingsDialog());
    }

    @SuppressLint("SetJavaScriptEnabled")
    private void setupWebView() {
        WebSettings settings = webView.getSettings();
        settings.setJavaScriptEnabled(true);
        settings.setDomStorageEnabled(true);
        settings.setDatabaseEnabled(true);
        settings.setAllowFileAccess(true);
        settings.setAllowContentAccess(true);
        settings.setLoadWithOverviewMode(true);
        settings.setUseWideViewPort(true);
        settings.setSupportZoom(false);
        settings.setLoadWithOverviewMode(false);
        settings.setUseWideViewPort(false);
        settings.setSupportZoom(true);
        settings.setBuiltInZoomControls(false);
        settings.setDisplayZoomControls(false);
        settings.setTextZoom(100);
        settings.setMixedContentMode(WebSettings.MIXED_CONTENT_ALWAYS_ALLOW);
        settings.setCacheMode(WebSettings.LOAD_DEFAULT);

        String defaultAgent = settings.getUserAgentString();
        settings.setUserAgentString(defaultAgent + " DevOpsRecoveryMobile/1.0.0");

        webView.setLayerType(View.LAYER_TYPE_HARDWARE, null);
        webView.addJavascriptInterface(new WebAppInterface(this), "AndroidApp");

        webView.setWebChromeClient(new WebChromeClient() {
            @Override
            public void onProgressChanged(WebView view, int newProgress) {
                if (newProgress < 100) {
                    progressBar.setVisibility(View.VISIBLE);
                    progressBar.setProgress(newProgress);
                } else {
                    progressBar.setVisibility(View.GONE);
                    swipeRefresh.setRefreshing(false);
                }
            }
        });

        webView.setWebViewClient(new WebViewClient() {
            @Override
            public void onPageStarted(WebView view, String url, Bitmap favicon) {
                super.onPageStarted(view, url, favicon);
                hasError = false;
            }

            @Override
            public void onPageFinished(WebView view, String url) {
                super.onPageFinished(view, url);
                swipeRefresh.setRefreshing(false);
                if (!hasError) {
                    errorOverlay.setVisibility(View.GONE);
                    webView.setVisibility(View.VISIBLE);
                    setStatusConnected(true);
                }
            }

            @Override
            public void onReceivedError(WebView view, WebResourceRequest request, WebResourceError error) {
                super.onReceivedError(view, request, error);
                if (request.isForMainFrame()) {
                    hasError = true;
                    showErrorOverlay();
                }
            }

            @Override
            public void onReceivedError(WebView view, int errorCode, String description, String failingUrl) {
                super.onReceivedError(view, errorCode, description, failingUrl);
                hasError = true;
                showErrorOverlay();
            }
        });
    }

    private void setupEventListeners() {
        swipeRefresh.setOnRefreshListener(this::reloadCurrentPage);
    }

    private void loadCurrentServer() {
        String serverUrl = getServerUrl();
        errorServerUrl.setText(serverUrl);
        hasError = false;
        errorOverlay.setVisibility(View.GONE);
        webView.setVisibility(View.VISIBLE);
        webView.loadUrl(serverUrl);
    }

    private void reloadCurrentPage() {
        String serverUrl = getServerUrl();
        errorServerUrl.setText(serverUrl);
        if (hasError) {
            loadCurrentServer();
        } else {
            webView.reload();
        }
    }

    private void showErrorOverlay() {
        webView.setVisibility(View.GONE);
        errorOverlay.setVisibility(View.VISIBLE);
        swipeRefresh.setRefreshing(false);
        setStatusConnected(false);
    }

    private void setStatusConnected(boolean connected) {
        GradientDrawable drawable = (GradientDrawable) statusIndicator.getBackground();
        if (drawable != null) {
            drawable.setColor(Color.parseColor(connected ? "#10b981" : "#ef4444"));
        }
    }

    private String getServerUrl() {
        return prefs.getString(KEY_SERVER_URL, DEFAULT_URL);
    }

    private void setServerUrl(String url) {
        prefs.edit().putString(KEY_SERVER_URL, url).apply();
    }

    private void showServerSettingsDialog() {
        LayoutInflater inflater = LayoutInflater.from(this);
        View dialogView = inflater.inflate(R.layout.dialog_server_settings, null);

        EditText editUrl = dialogView.findViewById(R.id.editServerUrl);
        Button presetHost = dialogView.findViewById(R.id.presetHost);
        Button presetEmulator = dialogView.findViewById(R.id.presetEmulator);

        editUrl.setText(getServerUrl());

        presetHost.setOnClickListener(v -> editUrl.setText(DEFAULT_URL));
        presetEmulator.setOnClickListener(v -> editUrl.setText(EMULATOR_URL));

        new AlertDialog.Builder(this)
                .setTitle(R.string.server_settings_title)
                .setView(dialogView)
                .setPositiveButton(R.string.btn_connect, (dialog, which) -> {
                    String input = editUrl.getText().toString().trim();
                    if (!input.isEmpty()) {
                        if (!input.startsWith("http://") && !input.startsWith("https://")) {
                            input = "http://" + input;
                        }
                        setServerUrl(input);
                        loadCurrentServer();
                        Toast.makeText(this, "Connecting to: " + input, Toast.LENGTH_SHORT).show();
                    }
                })
                .setNegativeButton(R.string.btn_cancel, null)
                .show();
    }
}
