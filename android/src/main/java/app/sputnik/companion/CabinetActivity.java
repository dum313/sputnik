package app.sputnik.companion;

import android.app.Activity;
import android.content.Context;
import android.content.Intent;
import android.graphics.Color;
import android.graphics.Typeface;
import android.net.Uri;
import android.os.Bundle;
import android.view.Gravity;
import android.view.View;
import android.view.WindowManager;
import android.webkit.*;
import android.widget.*;
import java.io.ByteArrayInputStream;
import java.io.InputStream;
import java.io.OutputStream;
import javax.net.ssl.HttpsURLConnection;

public final class CabinetActivity extends Activity {
    private MacClient mac;
    private String downloadTarget;
    private CabinetProxy proxy;
    private WebView cabinet;
    private ValueCallback<Uri[]> fileRequest;

    static Intent inboxIntent(Context context) {
        return new Intent(context, CabinetActivity.class).putExtra("inbox", true);
    }

    static Intent handoffIntent(Context context) {
        return new Intent(context, CabinetActivity.class).putExtra("handoffs", true);
    }

    private String initialPath() throws Exception {
        Uri card = getIntent().getData();
        if (card == null && getIntent().getBooleanExtra("handoffs", false)) return "/?panel=handoffs";
        if (card == null) return getIntent().getBooleanExtra("inbox", false) ? "/?panel=inbox" : "/";
        if (!"sputnik-widget".equals(card.getScheme()) || !"card".equals(card.getAuthority())
                || card.getPathSegments().size() != 1 || !NextWidget.binding(mac).equals(card.getLastPathSegment()))
            throw new IllegalArgumentException();
        String kind = card.getQueryParameter("widget"), id = card.getQueryParameter("id");
        if (id == null || id.isEmpty() || id.length() > 1024) throw new IllegalArgumentException();
        Uri.Builder path = new Uri.Builder().path("/").appendQueryParameter("widget", kind)
                .appendQueryParameter("id", id);
        if ("meeting".equals(kind)) {
            String source = card.getQueryParameter("source");
            if (!"local".equals(source) && !"google".equals(source)) throw new IllegalArgumentException();
            path.appendQueryParameter("source", source);
        } else if (!("task".equals(kind) || "pledge".equals(kind)) || !id.matches("[1-9][0-9]{0,18}")) {
            throw new IllegalArgumentException();
        }
        return path.build().toString();
    }

    @Override
    protected void onCreate(Bundle state) {
        super.onCreate(state);
        getWindow().addFlags(WindowManager.LayoutParams.FLAG_SECURE);
        final String initialPage;
        try {
            mac = new DeviceStore(this).load();
            if (mac == null) {
                finish();
                return;
            }
            initialPage = initialPath();
            proxy = new CabinetProxy(mac);
        } catch (Exception failure) {
            Toast.makeText(this, "Не удалось открыть кабинет. Проверьте связь с Mac.", Toast.LENGTH_LONG).show();
            finish();
            return;
        }

        LinearLayout root = new LinearLayout(this);
        root.setOrientation(LinearLayout.VERTICAL);
        root.setBackgroundColor(0xff101d21);
        root.setOnApplyWindowInsetsListener((view, insets) -> {
            view.setPadding(insets.getSystemWindowInsetLeft(), insets.getSystemWindowInsetTop(),
                    insets.getSystemWindowInsetRight(), insets.getSystemWindowInsetBottom());
            return insets;
        });
        LinearLayout bar = new LinearLayout(this);
        bar.setGravity(Gravity.CENTER_VERTICAL);
        bar.setPadding(dp(14), 0, dp(8), 0);
        ImageView icon = new ImageView(this);
        icon.setImageResource(getApplicationInfo().icon);
        bar.addView(icon, new LinearLayout.LayoutParams(dp(26), dp(26)));
        TextView title = new TextView(this);
        title.setText("Кабинет Mac");
        title.setTypeface(Typeface.create("sans-serif-medium", Typeface.NORMAL));
        title.setPadding(dp(8), 0, 0, 0);
        title.setTextColor(0xfff1f8f4);
        title.setTextSize(17);
        title.setSingleLine();
        title.setEllipsize(android.text.TextUtils.TruncateAt.END);
        bar.addView(title, new LinearLayout.LayoutParams(0, -2, 1));
        Button day = new Button(this, null, android.R.attr.borderlessButtonStyle);
        day.setText("Мой день");
        day.setAllCaps(false);
        day.setTextSize(14);
        day.setTextColor(0xff8be0c1);
        day.setMinWidth(0);
        day.setMinimumWidth(0);
        day.setPadding(dp(6), 0, dp(6), 0);
        day.setOnClickListener(view -> startActivity(new Intent(this, OfflineDayActivity.class)));
        bar.addView(day, new LinearLayout.LayoutParams(-2, dp(48)));
        Button quick = new Button(this, null, android.R.attr.borderlessButtonStyle);
        quick.setText("Быстрый ввод");
        quick.setTextSize(14);
        quick.setTextColor(0xff8be0c1);
        quick.setAllCaps(false);
        quick.setMinWidth(0);
        quick.setMinimumWidth(0);
        quick.setPadding(dp(6), 0, dp(6), 0);
        quick.setOnClickListener(view -> finish());
        bar.addView(quick, new LinearLayout.LayoutParams(-2, dp(48)));
        root.addView(bar);
        cabinet = new WebView(this);
        cabinet.setSaveEnabled(false);
        cabinet.setImportantForAutofill(View.IMPORTANT_FOR_AUTOFILL_NO_EXCLUDE_DESCENDANTS);
        cabinet.setBackgroundColor(Color.rgb(16, 29, 33));
        WebSettings web = cabinet.getSettings();
        web.setJavaScriptEnabled(true);
        web.setAllowFileAccess(false);
        web.setAllowContentAccess(false);
        web.setAllowFileAccessFromFileURLs(false);
        web.setAllowUniversalAccessFromFileURLs(false);
        web.setGeolocationEnabled(false);
        web.setMixedContentMode(WebSettings.MIXED_CONTENT_NEVER_ALLOW);
        web.setCacheMode(WebSettings.LOAD_NO_CACHE);
        web.setJavaScriptCanOpenWindowsAutomatically(false);
        web.setSupportMultipleWindows(false);
        // The cabinet also uses origin-local UI preferences. Each opening gets a fresh origin.
        web.setDomStorageEnabled(true);
        WebStorage.getInstance().deleteAllData();
        cabinet.setWebViewClient(new WebViewClient() {
            @Override
            public boolean shouldOverrideUrlLoading(WebView view, WebResourceRequest request) {
                Uri target = request.getUrl();
                if (owns(target)) return false;
                String scheme = target.getScheme();
                if (request.isForMainFrame() && request.hasGesture() && !request.isRedirect()
                        && ("https".equals(scheme) || "http".equals(scheme))
                        && target.getHost() != null && target.getUserInfo() == null) {
                    try {
                        startActivity(new Intent(Intent.ACTION_VIEW, target).addCategory(Intent.CATEGORY_BROWSABLE));
                    } catch (android.content.ActivityNotFoundException unavailable) {
                        Toast.makeText(CabinetActivity.this, "На телефоне нет браузера для этой ссылки.",
                                Toast.LENGTH_SHORT).show();
                    }
                }
                return true;
            }
            @Override
            public WebResourceResponse shouldInterceptRequest(WebView view, WebResourceRequest request) {
                if (owns(request.getUrl()))
                    return null;
                return new WebResourceResponse("text/plain", "UTF-8", 403, "Forbidden",
                        java.util.Collections.emptyMap(), new ByteArrayInputStream(new byte[0]));
            }
        });
        cabinet.setWebChromeClient(new WebChromeClient() {
            @Override
            public boolean onShowFileChooser(WebView view, ValueCallback<Uri[]> result, FileChooserParams params) {
                if (fileRequest != null)
                    fileRequest.onReceiveValue(null);
                fileRequest = result;
                Intent choose = new Intent(Intent.ACTION_OPEN_DOCUMENT).addCategory(Intent.CATEGORY_OPENABLE);
                choose.setType("*/*");
                choose.putExtra(
                        Intent.EXTRA_ALLOW_MULTIPLE, params.getMode() == FileChooserParams.MODE_OPEN_MULTIPLE);
                try {
                    startActivityForResult(choose, 1);
                } catch (android.content.ActivityNotFoundException absent) {
                    fileRequest = null;
                    result.onReceiveValue(null);
                }
                return true;
            }
        });
        cabinet.setDownloadListener((url, agent, disposition, mime, bytes) -> {
            Uri source = Uri.parse(url);
            String path = source.getEncodedPath();
            if (source.getEncodedQuery() != null)
                path += "?" + source.getEncodedQuery();
            if (!owns(source) || !CabinetProxy.validTarget(path) || bytes > 64L * 1024 * 1024) {
                Toast.makeText(this, "Этот файл нельзя сохранить на телефон.", Toast.LENGTH_LONG).show();
                return;
            }
            downloadTarget = path;
            Intent save = new Intent(Intent.ACTION_CREATE_DOCUMENT).addCategory(Intent.CATEGORY_OPENABLE);
            save.setType(mime != null && !mime.isEmpty() ? mime : "application/octet-stream");
            save.putExtra(Intent.EXTRA_TITLE, URLUtil.guessFileName(url, disposition, mime));
            try {
                startActivityForResult(save, 2);
            } catch (android.content.ActivityNotFoundException absent) {
                downloadTarget = null;
            }
        });
        root.addView(cabinet, new LinearLayout.LayoutParams(-1, 0, 1));
        setContentView(root);

        CookieManager jar = CookieManager.getInstance();
        jar.setAcceptCookie(true);
        jar.setAcceptThirdPartyCookies(cabinet, false);
        String url = proxy.origin + "/";
        jar.setCookie(url, proxy.cookie + "; HttpOnly; SameSite=Strict; Path=/", ok -> {
            if (!isFinishing() && !isDestroyed() && Boolean.TRUE.equals(ok))
                cabinet.loadUrl(proxy.origin + initialPage);
        });
    }

    private int dp(int value) {
        return Math.round(value * getResources().getDisplayMetrics().density);
    }

    private boolean owns(Uri url) {
        return proxy != null && "http".equals(url.getScheme())
                && proxy.authority.equals(url.getEncodedAuthority());
    }

    @Override
    protected void onActivityResult(int requestCode, int resultCode, Intent data) {
        super.onActivityResult(requestCode, resultCode, data);
        if (requestCode == 2 && downloadTarget != null) {
            String target = downloadTarget;
            downloadTarget = null;
            Uri dest = data == null ? null : data.getData();
            if (resultCode == RESULT_OK && dest != null && "content".equals(dest.getScheme())) {
                new Thread(() -> saveFile(target, dest), "sputnik-save-document").start();
            }
        }
        if (requestCode == 1 && fileRequest != null) {
            java.util.ArrayList<Uri> selected = new java.util.ArrayList<>();
            if (resultCode == RESULT_OK && data != null) {
                if (data.getClipData() != null) {
                    for (int i = 0; i < data.getClipData().getItemCount(); i++)
                        addDocument(selected, data.getClipData().getItemAt(i).getUri());
                } else {
                    addDocument(selected, data.getData());
                }
            }
            fileRequest.onReceiveValue(selected.isEmpty() ? null : selected.toArray(new Uri[0]));
            fileRequest = null;
        }
    }
    private void saveFile(String path, Uri dest) {
        HttpsURLConnection remote = null;
        java.io.File temp = null;
        boolean saved = false;
        try {
            remote = mac.open("GET", "/v1/cabinet" + path);
            if (remote.getResponseCode() != 200)
                throw new java.io.IOException();
            temp = java.io.File.createTempFile("sputnik-download-", ".part", getCacheDir());
            try (InputStream input = remote.getInputStream();
                    OutputStream out = new java.io.FileOutputStream(temp)) {
                byte[] buffer = new byte[16384];
                long total = 0;
                int count;
                while ((count = input.read(buffer)) >= 0) {
                    total += count;
                    if (total > 64L * 1024 * 1024)
                        throw new java.io.IOException();
                    out.write(buffer, 0, count);
                }
            }
            try (InputStream input = new java.io.FileInputStream(temp);
                    OutputStream out = getContentResolver().openOutputStream(dest)) {
                if (out == null)
                    throw new java.io.IOException();
                byte[] buffer = new byte[16384];
                int count;
                while ((count = input.read(buffer)) >= 0) out.write(buffer, 0, count);
            }
            saved = true;
        } catch (Exception failure) {
            // Notify through the UI without logging document paths or response bodies.
        } finally {
            if (remote != null)
                remote.disconnect();
            if (temp != null)
                temp.delete();
        }
        String message = saved ? "Файл сохранён." : "Не удалось скачать файл с Mac.";
        runOnUiThread(() -> Toast.makeText(this, message, Toast.LENGTH_LONG).show());
    }

    private void addDocument(java.util.List<Uri> selected, Uri item) {
        if (item != null && "content".equals(item.getScheme()))
            selected.add(item);
    }
    @Override
    public void onBackPressed() {
        if (cabinet != null && cabinet.canGoBack())
            cabinet.goBack();
        else
            super.onBackPressed();
    }
    @Override
    protected void onDestroy() {
        if (fileRequest != null)
            fileRequest.onReceiveValue(null);
        if (proxy != null) {
            String name = proxy.cookie.split("=", 2)[0];
            CookieManager.getInstance().setCookie(proxy.origin + "/", name + "=; Max-Age=0; Path=/; HttpOnly");
            proxy.close();
        }
        if (cabinet != null) {
            cabinet.stopLoading();
            cabinet.clearHistory();
            cabinet.clearCache(true);
            WebStorage.getInstance().deleteAllData();
            ((android.view.ViewGroup) cabinet.getParent()).removeView(cabinet);
            cabinet.destroy();
        }
        super.onDestroy();
    }
}
