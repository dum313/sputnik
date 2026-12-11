package app.sputnik.companion;

import android.app.Activity;
import android.content.ClipData;
import android.content.Intent;
import android.net.Uri;
import android.database.Cursor;
import android.provider.OpenableColumns;
import java.io.IOException;
import android.os.Bundle;
import android.text.Editable;
import android.text.Html;
import android.text.InputType;
import android.text.Spanned;
import android.text.TextWatcher;
import android.text.style.URLSpan;
import android.view.View;
import android.view.WindowManager;
import android.view.inputmethod.EditorInfo;
import android.widget.*;
import java.util.LinkedHashSet;
import java.util.UUID;

/** Receive text and links through the system share sheet; save only after confirmation. */
public final class ShareActivity extends Activity {
    private EditText editor;
    private TextView feedback;
    private RadioButton task, inbox;
    private Button save;
    private String requestId;

    private static void addPart(LinkedHashSet<String> parts, CharSequence text) {
        if (text == null) return;
        String value = text.toString().trim();
        if (!value.isEmpty()) parts.add(value);
    }

    private static void addLinks(LinkedHashSet<String> links, CharSequence text) {
        if (!(text instanceof Spanned)) return;
        Spanned spans = (Spanned) text;
        for (URLSpan span : spans.getSpans(0, spans.length(), URLSpan.class))
            addLink(links, span.getURL());
    }

    private static void addLink(LinkedHashSet<String> links, String raw) {
        if (raw == null) return;
        Uri url = Uri.parse(raw.trim());
        if (("https".equalsIgnoreCase(url.getScheme()) || "http".equalsIgnoreCase(url.getScheme()))
                && url.getHost() != null) links.add(url.toString());
    }

    static String sharedText(Intent message) {
        if (message == null || !Intent.ACTION_SEND.equals(message.getAction())
                || message.getType() == null || !message.getType().startsWith("text/")) return "";
        LinkedHashSet<String> parts = new LinkedHashSet<>();
        LinkedHashSet<String> links = new LinkedHashSet<>();
        addPart(parts, message.getCharSequenceExtra(Intent.EXTRA_SUBJECT));
        CharSequence text = message.getCharSequenceExtra(Intent.EXTRA_TEXT);
        if ("text/html".equals(message.getType()) && text != null && !(text instanceof Spanned))
            text = Html.fromHtml(text.toString(), Html.FROM_HTML_MODE_COMPACT);
        addPart(parts, text);
        addLinks(links, text);
        String html = message.getStringExtra(Intent.EXTRA_HTML_TEXT);
        if (html != null) {
            Spanned rich = Html.fromHtml(html, Html.FROM_HTML_MODE_COMPACT);
            if (text == null || text.length() == 0) addPart(parts, rich);
            addLinks(links, rich);
        }
        ClipData clip = message.getClipData();
        if (clip != null) {
            for (int i = 0; i < clip.getItemCount(); i++) {
                ClipData.Item item = clip.getItemAt(i);
                addPart(parts, item.getText());
                addLinks(links, item.getText());
                if (item.getUri() != null) addLink(links, item.getUri().toString());
            }
        }
        if (message.getData() != null) addLink(links, message.getData().toString());
        String combined = String.join("\n", parts);
        for (String link : links) if (!combined.contains(link)) parts.add(link);
        return String.join("\n", parts);
    }

    private int dp(int v) { return Math.round(getResources().getDisplayMetrics().density * v); }

    @Override protected void onCreate(Bundle state) {
        super.onCreate(state);
        getWindow().addFlags(WindowManager.LayoutParams.FLAG_SECURE);
        requestId = state == null ? UUID.randomUUID().toString() : state.getString("request_id", UUID.randomUUID().toString());
        Intent message = getIntent();
        if (message != null && Intent.ACTION_SEND.equals(message.getAction()) && message.getType() != null
                && !message.getType().startsWith("text/")) {
            showAttachment(message);
            return;
        }
        String original;
        try {
            original = sharedText(getIntent());
        } catch (RuntimeException invalid) {
            original = "";
        }
        if (original.isEmpty()) {
            Toast.makeText(this, "Выберите текст или ссылку для Спутника.", Toast.LENGTH_LONG).show();
            finish();
            return;
        }
        ScrollView scroll = new ScrollView(this);
        scroll.setFillViewport(true);
        LinearLayout page = new LinearLayout(this);
        page.setOrientation(LinearLayout.VERTICAL);
        page.setPadding(dp(20), dp(22), dp(20), dp(16));
        page.setFocusableInTouchMode(true);
        scroll.setOnApplyWindowInsetsListener((view, insets) -> {
            view.setPadding(insets.getSystemWindowInsetLeft(), insets.getSystemWindowInsetTop(),
                    insets.getSystemWindowInsetRight(), insets.getSystemWindowInsetBottom());
            return insets;
        });
        TextView title = new TextView(this);
        title.setText("Сохранить в Спутник");
        title.setTextSize(26);
        page.addView(title);
        RadioGroup kinds = new RadioGroup(this);
        kinds.setOrientation(LinearLayout.HORIZONTAL);
        task = new RadioButton(this);
        task.setText("Задача");
        RadioButton note = new RadioButton(this);
        note.setText("Заметка");
        inbox = new RadioButton(this);
        inbox.setText("Входящие");
        kinds.addView(inbox);
        kinds.addView(task);
        kinds.addView(note);
        inbox.setChecked(true);
        page.addView(kinds);
        editor = new EditText(this);
        editor.setHint("Текст или ссылка");
        editor.setMinLines(4);
        editor.setGravity(android.view.Gravity.TOP | android.view.Gravity.START);
        editor.setInputType(InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_FLAG_MULTI_LINE | InputType.TYPE_TEXT_FLAG_NO_SUGGESTIONS);
        editor.setImportantForAutofill(View.IMPORTANT_FOR_AUTOFILL_NO);
        editor.setImeOptions(EditorInfo.IME_FLAG_NO_PERSONALIZED_LEARNING);
        editor.setSaveEnabled(false);
        editor.setText(original);
        page.addView(editor);
        feedback = new TextView(this);
        feedback.setAccessibilityLiveRegion(View.ACCESSIBILITY_LIVE_REGION_POLITE);
        page.addView(feedback);
        save = new Button(this);
        save.setAllCaps(false);
        save.setText("Сохранить на телефоне");
        save.setOnClickListener(v -> save());
        page.addView(save);
        editor.addTextChangedListener(new TextWatcher() {
            public void beforeTextChanged(CharSequence s, int start, int count, int after) {}
            public void onTextChanged(CharSequence s, int start, int before, int count) { validateText(); }
            public void afterTextChanged(Editable text) {}
        });
        validateText();
        scroll.addView(page);
        setContentView(scroll);
    }

    private void showAttachment(Intent message) {
        LinearLayout page = new LinearLayout(this);
        page.setOrientation(LinearLayout.VERTICAL);
        page.setPadding(dp(20), dp(45), dp(20), dp(18));
        TextView title = new TextView(this);
        title.setText("Вложение во входящие");
        title.setTextSize(24);
        feedback = new TextView(this);
        feedback.setText("Открываю файл…");
        feedback.setAccessibilityLiveRegion(View.ACCESSIBILITY_LIVE_REGION_POLITE);
        save = new Button(this);
        save.setAllCaps(false);
        save.setText("Сохранить вложение");
        save.setEnabled(false);
        page.addView(title);
        page.addView(feedback);
        page.addView(save);
        setContentView(page);
        new Thread(() -> {
            try {
                Uri stream = message.getParcelableExtra(Intent.EXTRA_STREAM);
                if (stream == null && message.getClipData() != null && message.getClipData().getItemCount() == 1)
                    stream = message.getClipData().getItemAt(0).getUri();
                if (stream == null || !"content".equals(stream.getScheme())) throw new IOException();
                final Uri uri = stream;
                String providerType = getContentResolver().getType(uri);
                final String type = providerType == null || providerType.endsWith("/*")
                        || providerType.equals("application/octet-stream") ? message.getType() : providerType;
                if (!("image/png".equals(type) || "image/jpeg".equals(type) || "application/pdf".equals(type)))
                    throw new IOException();
                String fallback = type.equals("application/pdf") ? "Документ.pdf" : type.equals("image/png") ? "Изображение.png" : "Фото.jpg";
                String name = fallback;
                try (Cursor cursor = getContentResolver().query(uri, new String[]{OpenableColumns.DISPLAY_NAME}, null, null, null)) {
                    if (cursor != null && cursor.moveToFirst() && !cursor.isNull(0)) {
                        String value = cursor.getString(0).replaceAll("[\\p{C}/\\\\]", "_").trim();
                        if (!value.isEmpty()) name = value.codePoints().limit(200)
                                .collect(StringBuilder::new, StringBuilder::appendCodePoint, StringBuilder::append).toString();
                    }
                }
                final String filename = name;
                MacClient mac = new DeviceStore(this).load();
                runOnUiThread(() -> {
                    if (isDestroyed()) return;
                    if (mac == null) {
                        feedback.setText("Подключите Mac в Спутнике и снова выберите вложение.");
                        return;
                    }
                    feedback.setText(filename + "\nОригинал сохранится на телефоне до доставки на Mac. До 20 МБ.");
                    save.setEnabled(true);
                    save.setOnClickListener(v -> {
                        save.setEnabled(false);
                        feedback.setText("Сохраняю вложение…");
                        new Thread(() -> {
                            try {
                                AttachmentQueue.save(this, mac, uri, type, filename, requestId);
                                SyncService.request(this);
                                SyncService.changed();
                                runOnUiThread(() -> {
                                    Toast.makeText(this, "Вложение сохранено для доставки на Mac", Toast.LENGTH_LONG).show();
                                    finish();
                                });
                            } catch (Exception failure) {
                                runOnUiThread(() -> {
                                    if (isDestroyed()) return;
                                    feedback.setText(failure instanceof IOException && ("Файл превышает 20 МБ.".equals(failure.getMessage())
                                            || "Нужен файл PNG, JPEG или PDF.".equals(failure.getMessage()))
                                            ? failure.getMessage() : "Не удалось сохранить вложение. Проверьте файл и попробуйте снова.");
                                    save.setEnabled(true);
                                });
                            }
                        }, "sputnik-store-attachment").start();
                    });
                });
            } catch (Exception unavailable) {
                runOnUiThread(() -> feedback.setText("Не удалось открыть файл. Выберите изображение PNG, JPEG или документ PDF."));
            }
        }, "sputnik-inspect-attachment").start();
    }

    private void validateText() {
        String text = editor.getText().toString().trim();
        int size = text.codePointCount(0, text.length());
        save.setEnabled(size > 0 && size <= 4000);
        feedback.setText(size > 4000 ? "До 4000 знаков. Сократите текст перед сохранением." : "");
    }

    private void save() {
        save.setEnabled(false);
        try {
            MacClient mac = new DeviceStore(this).load();
            String kind = inbox.isChecked() ? "inbox" : task.isChecked() ? "task" : "note";
            CaptureQueue.saveCapture(this, mac, kind,
                    editor.getText().toString().trim(), requestId);
            Toast.makeText(this, mac == null ? "Сохранено на телефоне. Подключите Mac в Спутнике."
                    : "Сохранено на телефоне", Toast.LENGTH_LONG).show();
            finish();
        } catch (Exception unavailable) {
            feedback.setText("Не удалось сохранить запись на телефоне. Текст остаётся здесь, можно повторить.");
            save.setEnabled(true);
        }
    }

    @Override protected void onSaveInstanceState(Bundle state) {
        super.onSaveInstanceState(state);
        state.putString("request_id", requestId);
    }
}
