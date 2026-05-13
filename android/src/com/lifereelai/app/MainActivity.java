package com.lifereelai.app;

import android.app.Activity;
import android.os.Bundle;
import android.webkit.WebChromeClient;
import android.webkit.WebResourceError;
import android.webkit.WebResourceRequest;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;

public class MainActivity extends Activity {
    private static final String LOCAL_URL = "http://127.0.0.1:8765";
    private WebView webView;

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        webView = new WebView(this);
        setContentView(webView);
        WebSettings settings = webView.getSettings();
        settings.setJavaScriptEnabled(true);
        settings.setDomStorageEnabled(true);
        settings.setLoadWithOverviewMode(true);
        settings.setUseWideViewPort(true);
        webView.setWebChromeClient(new WebChromeClient());
        webView.setWebViewClient(new WebViewClient() {
            @Override
            public void onReceivedError(WebView view, WebResourceRequest request, WebResourceError error) {
                if (request.isForMainFrame()) showHelp();
            }
        });
        webView.loadUrl(LOCAL_URL);
    }

    private void showHelp() {
        String html = "<!doctype html><html><head><meta name='viewport' content='width=device-width,initial-scale=1'>" +
                "<style>body{font-family:sans-serif;background:#f7f7f4;color:#1b1d1f;margin:0;padding:24px;line-height:1.5}" +
                ".card{background:white;border:1px solid #dbddd6;border-radius:8px;padding:18px;box-shadow:0 8px 24px #0001}" +
                "code{background:#eef2ee;padding:2px 5px;border-radius:4px}</style></head><body><div class='card'>" +
                "<h1>Life Reel AI</h1><p>The local backend is not running yet.</p>" +
                "<p>In Termux, run:</p><p><code>cd life-reel-ai</code></p><p><code>sh start_background.sh</code></p>" +
                "<p>Then reopen this app. The backend should be available at <code>http://127.0.0.1:8765</code>.</p>" +
                "</div></body></html>";
        webView.loadDataWithBaseURL(null, html, "text/html", "utf-8", null);
    }
}
