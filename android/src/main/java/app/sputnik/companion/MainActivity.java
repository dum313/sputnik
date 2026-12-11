package app.sputnik.companion;

import android.app.Activity;
import android.app.AlertDialog;
import android.content.ClipData;
import android.content.ClipboardManager;
import android.content.Intent;
import android.graphics.Typeface;
import android.graphics.drawable.GradientDrawable;
import android.net.Uri;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.text.Editable;
import android.text.InputFilter;
import android.text.InputType;
import android.text.TextWatcher;
import android.view.Gravity;
import android.view.View;
import android.view.WindowManager;
import android.widget.*;
import java.text.DateFormat;
import java.util.Date;
import java.util.Locale;
import java.util.UUID;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import javax.net.ssl.SSLException;
import org.json.JSONArray;
import org.json.JSONObject;

public final class MainActivity extends Activity {
    private static final int BG = 0xff101d21, PANEL = 0xff1a2c30, FIELD = 0xff24393d;
    private static final int INK = 0xfff1f8f4, DIM = 0xffb4c8c5, ACCENT = 0xff8be0c1, WARN = 0xfff5c782;
    private final ExecutorService network = Executors.newSingleThreadExecutor();
    private final Handler timer = new Handler(Looper.getMainLooper());
    private final Runnable pulse = new Runnable() {
        @Override
        public void run() {
            if (mac != null && !busy)
                refresh();
            timer.postDelayed(this, 60000);
        }
    };
    private DeviceStore store;
    private MacClient mac;
    private LinearLayout page, agenda;
    private TextView status, connection, preview, updated, feedback;
    private EditText invitation, draft;
    private Button connect, paste, refreshButton, send, forget;
    private RadioGroup kinds;
    private RadioButton task, note;
    private boolean busy;
    private boolean sending;
    private String lastDraft, lastKind, retryId;
    private long checked;

    @Override
    protected void onCreate(Bundle saved) {
        super.onCreate(saved);
        getWindow().addFlags(WindowManager.LayoutParams.FLAG_SECURE);
        store = new DeviceStore(this);
        boolean lost = false;
        try {
            mac = store.load();
        } catch (Exception failure) {
            store.clear();
            lost = true;
        }
        Uri link = getIntent().getData();
        getIntent().setData(null);
        if (mac == null) {
            pairing(link == null ? "" : link.toString());
            if (lost)
                say("Создайте новую ссылку подключения в Спутнике на Mac.", WARN);
        } else {
            dashboard();
            if (saved == null)
                openCabinet();
            if (link != null)
                Toast.makeText(this, "Сначала отвяжите текущий Mac, чтобы подключить другой.", Toast.LENGTH_LONG)
                        .show();
        }
    }
    @Override
    protected void onNewIntent(Intent intent) {
        super.onNewIntent(intent);
        Uri link = intent.getData();
        intent.setData(null);
        setIntent(intent);
        if (link == null || busy)
            return;
        if (mac == null) {
            pairing(link.toString());
        } else {
            Toast.makeText(this, "Сначала отвяжите текущий Mac, чтобы подключить другой.", Toast.LENGTH_LONG)
                    .show();
        }
    }
    @Override
    protected void onResume() {
        super.onResume();
        if (mac != null && !busy)
            refresh();
        timer.removeCallbacks(pulse);
        timer.postDelayed(pulse, 60000);
    }
    @Override
    protected void onPause() {
        timer.removeCallbacks(pulse);
        super.onPause();
    }
    @Override
    protected void onDestroy() {
        network.shutdown();
        super.onDestroy();
    }

    private int dp(int n) {
        return Math.round(getResources().getDisplayMetrics().density * n);
    }
    private GradientDrawable shape(int color, int radius) {
        GradientDrawable shape = new GradientDrawable();
        shape.setColor(color);
        shape.setCornerRadius(dp(radius));
        return shape;
    }
    private LinearLayout column() {
        LinearLayout v = new LinearLayout(this);
        v.setOrientation(LinearLayout.VERTICAL);
        return v;
    }
    private void add(LinearLayout box, View v, int top) {
        LinearLayout.LayoutParams params = new LinearLayout.LayoutParams(-1, -2);
        params.topMargin = dp(top);
        box.addView(v, params);
    }
    private TextView text(String value, int size, int color, boolean bold) {
        TextView t = new TextView(this);
        t.setText(value);
        t.setTextColor(color);
        t.setTextSize(size);
        t.setTypeface(Typeface.create(bold ? "sans-serif-medium" : "sans-serif", Typeface.NORMAL));
        return t;
    }
    private Button button(String label, boolean primary, View.OnClickListener action) {
        Button b = new Button(this);
        b.setText(label);
        b.setAllCaps(false);
        b.setTextSize(16);
        b.setTextColor(primary ? BG : INK);
        b.setMinHeight(dp(48));
        b.setBackground(shape(primary ? ACCENT : FIELD, 12));
        b.setOnClickListener(action);
        return b;
    }
    private EditText field(String hint, int flags) {
        EditText e = new EditText(this);
        e.setTextSize(16);
        e.setTextColor(INK);
        e.setHintTextColor(DIM);
        e.setHint(hint);
        e.setBackground(shape(FIELD, 10));
        e.setInputType(flags | InputType.TYPE_TEXT_FLAG_NO_SUGGESTIONS);
        e.setPadding(dp(14), dp(12), dp(14), dp(12));
        e.setImportantForAutofill(View.IMPORTANT_FOR_AUTOFILL_NO);
        e.setImeOptions(e.getImeOptions() | android.view.inputmethod.EditorInfo.IME_FLAG_NO_PERSONALIZED_LEARNING);
        e.setSaveEnabled(false);
        return e;
    }
    private LinearLayout card(String title, int top) {
        LinearLayout c = column();
        c.setPadding(dp(18), dp(16), dp(18), dp(16));
        c.setBackground(shape(PANEL, 16));
        add(page, c, top);
        add(c, text(title, 20, INK, true), 0);
        return c;
    }
    private void shell(String heading) {
        ScrollView scroll = new ScrollView(this);
        scroll.setFillViewport(true);
        scroll.setBackgroundColor(BG);
        scroll.setOnApplyWindowInsetsListener((v, insets) -> {
            v.setPadding(insets.getSystemWindowInsetLeft(), insets.getSystemWindowInsetTop(),
                    insets.getSystemWindowInsetRight(), insets.getSystemWindowInsetBottom());
            return insets;
        });
        page = column();
        page.setPadding(dp(20), dp(24), dp(20), dp(24));
        page.setFocusableInTouchMode(true);
        LinearLayout brand = new LinearLayout(this);
        brand.setGravity(Gravity.CENTER_VERTICAL);
        ImageView icon = new ImageView(this);
        icon.setImageResource(getApplicationInfo().icon);
        brand.addView(icon, new LinearLayout.LayoutParams(dp(32), dp(32)));
        TextView name = text("Спутник", 18, INK, true);
        name.setPadding(dp(10), 0, 0, 0);
        brand.addView(name);
        add(page, brand, 0);
        add(page, text(heading, 32, INK, true), 24);
        scroll.addView(page);
        setContentView(scroll);
    }
    private void say(String value, int color) {
        status.setText(value);
        status.setTextColor(color);
    }
    private void pairing(String link) {
        checked = 0;
        retryId = null;
        lastDraft = null;
        lastKind = null;
        shell("Связь с Mac");
        add(page,
                text("Откройте настройки Спутника на Mac и создайте ссылку для Android. Телефону нужен доступ к "
                     + "сети этого Mac.",
                        16, DIM, false),
                12);
        LinearLayout c = card("Подключение", 20);
        invitation =
                field("Ссылка со Спутника", InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_VARIATION_PASSWORD);
        invitation.setSingleLine(true);
        invitation.setFilters(new InputFilter[] {new InputFilter.LengthFilter(2048)});
        add(c, invitation, 14);
        paste = button("Вставить из буфера", false, v -> {
            ClipboardManager cb = getSystemService(ClipboardManager.class);
            ClipData clip = cb.getPrimaryClip();
            if (clip != null && clip.getItemCount() > 0 && clip.getItemAt(0).getText() != null)
                invitation.setText(clip.getItemAt(0).getText());
            else
                say("В буфере нет ссылки. Скопируйте ссылку с Mac.", WARN);
        });
        add(c, paste, 10);
        preview = text("", 15, DIM, false);
        add(c, preview, 12);
        connect = button("Подключить Mac", true, v -> pair());
        add(c, connect, 12);
        status = text("", 15, DIM, false);
        status.setAccessibilityLiveRegion(View.ACCESSIBILITY_LIVE_REGION_POLITE);
        add(page, status, 16);
        invitation.addTextChangedListener(new TextWatcher() {
            public void beforeTextChanged(CharSequence s, int start, int count, int after) {
            }
            public void onTextChanged(CharSequence s, int start, int before, int count) {
                showHost();
            }
            public void afterTextChanged(Editable s) {
            }
        });
        invitation.setText(link);
        showHost();
    }
    private MacClient.Invitation parseInvitation() {
        return new MacClient.Invitation(Uri.parse(invitation.getText().toString().trim()));
    }
    private void showHost() {
        boolean valid = false;
        try {
            MacClient target = parseInvitation().mac;
            preview.setText("Адрес Mac · " + target.host + "  ·  " + target.port);
            valid = true;
        } catch (RuntimeException invalid) {
            preview.setText(invitation.length() == 0 ? "" : "Проверьте, что ссылка с Mac скопирована целиком.");
        }
        connect.setEnabled(valid && !busy);
        connect.setAlpha(connect.isEnabled() ? 1f : 0.5f);
    }
    private void pair() {
        MacClient.Invitation chosen;
        try {
            chosen = parseInvitation();
        } catch (RuntimeException invalid) {
            showHost();
            return;
        }
        say("Проверяю Mac…", DIM);
        perform(
                ()
                        -> {
                    MacClient result = chosen.mac.pair(chosen.code);
                    try {
                        store.save(result);
                    } catch (Exception storage) {
                        try {
                            result.request("DELETE", "/v1/device", null);
                        } catch (Exception ignored) {
                        }
                        throw storage;
                    }
                    return result;
                },
                paired -> {
                    mac = paired;
                    dashboard();
                    openCabinet();
                });
    }
    private void openCabinet() {
        startActivity(new Intent(this, CabinetActivity.class));
    }

    private void dashboard() {
        shell("Мой день");
        connection = text(mac.host, 15, DIM, false);
        add(page, connection, 6);
        status = text("", 15, ACCENT, true);
        status.setAccessibilityLiveRegion(View.ACCESSIBILITY_LIVE_REGION_POLITE);
        add(page, status, 6);
        add(page, button("Открыть полный кабинет", true, v -> openCabinet()), 14);
        LinearLayout c = card("Ближайшие дела", 16);
        updated = text("", 13, DIM, false);
        add(c, updated, 4);
        agenda = column();
        add(c, agenda, 8);
        refreshButton = button("Обновить", false, v -> refresh());
        add(c, refreshButton, 12);
        c = card("Быстрый ввод", 16);
        kinds = new RadioGroup(this);
        kinds.setOrientation(LinearLayout.HORIZONTAL);
        task = new RadioButton(this);
        note = new RadioButton(this);
        task.setId(View.generateViewId());
        note.setId(View.generateViewId());
        task.setText("Задача");
        note.setText("Заметка");
        task.setTextColor(INK);
        note.setTextColor(INK);
        kinds.addView(task);
        kinds.addView(note);
        task.setChecked(true);
        add(c, kinds, 8);
        draft = field("Что сохранить на Mac?", InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_FLAG_MULTI_LINE);
        draft.setMinLines(2);
        draft.setMaxLines(6);
        draft.setGravity(Gravity.TOP);
        draft.setFilters(new InputFilter[] {new InputFilter.LengthFilter(2000)});
        add(c, draft, 8);
        send = button("Сохранить на Mac", true, v -> capture());
        add(c, send, 12);
        feedback = text("", 15, DIM, false);
        feedback.setVisibility(View.GONE);
        feedback.setAccessibilityLiveRegion(View.ACCESSIBILITY_LIVE_REGION_POLITE);
        add(c, feedback, 8);
        forget = button("Отвязать телефон", false, v -> confirmForget());
        add(page, forget, 18);
    }
    private void feedback(String value, int color) {
        feedback.setVisibility(View.VISIBLE);
        feedback.setTextColor(color);
        feedback.setText(value);
    }
    private void refresh() {
        if (busy || mac == null)
            return;
        MacClient selected = mac;
        say("Проверяю связь…", DIM);
        perform(() -> selected.request("GET", "/v1/today", null).getJSONArray("items"), items -> {
            checked = System.currentTimeMillis();
            say("Mac на связи", ACCENT);
            updated.setText("Обновлено в "
                    + DateFormat.getTimeInstance(DateFormat.SHORT, new Locale("ru", "RU"))
                              .format(new Date(checked)));
            agenda.removeAllViews();
            if (items.length() == 0)
                add(agenda, text("Ближайших дел пока нет.", 16, DIM, false), 4);
            for (int i = 0; i < items.length(); i++) {
                JSONObject entry = items.optJSONObject(i);
                if (entry == null)
                    continue;
                add(agenda, text(entry.optString("title", ""), 17, INK, true), i == 0 ? 0 : 14);
                String due = entry.isNull("due") ? "" : entry.optString("due", "");
                if (!due.isEmpty())
                    add(agenda, text(due, 14, DIM, false), 3);
            }
        });
    }
    private void capture() {
        String value = draft.getText().toString().trim(), kind = task.isChecked() ? "task" : "note";
        if (value.isEmpty()) {
            draft.setError("Введите текст");
            return;
        }
        if (retryId == null || !kind.equals(lastKind) || !value.equals(lastDraft))
            retryId = UUID.randomUUID().toString();
        lastKind = kind;
        lastDraft = value;
        String id = retryId;
        MacClient selected = mac;
        sending = true;
        feedback("Сохраняю…", DIM);
        perform(()
                        -> selected.request("POST", "/v1/capture",
                                           new JSONObject()
                                                   .put("kind", kind)
                                                   .put("text", value)
                                                   .put("request_id", id))
                                   .getBoolean("ok"),
                saved -> {
                    if (!saved) {
                        feedback("Mac не подтвердил сохранение.", WARN);
                        return;
                    }
                    draft.setText("");
                    lastDraft = null;
                    retryId = null;
                    feedback("task".equals(kind) ? "Задача сохранена на Mac." : "Заметка сохранена на Mac.",
                            ACCENT);
                    refresh();
                });
    }
    private void confirmForget() {
        new AlertDialog.Builder(this)
                .setTitle("Отвязать телефон?")
                .setMessage("Спутник на Mac отзовёт доступ этого телефона.")
                .setNegativeButton("Отмена", null)
                .setNeutralButton("Забыть на телефоне",
                        (dialog, which) -> {
                            new AlertDialog.Builder(this)
                                    .setTitle("Забыть этот Mac?")
                                    .setMessage("С телефона будут удалены данные подключения. Доступ устройства "
                                                + "можно отозвать в настройках Спутника на Mac.")
                                    .setNegativeButton("Отмена", null)
                                    .setPositiveButton("Забыть",
                                            (confirm, action) -> {
                                                store.clear();
                                                mac = null;
                                                pairing("");
                                                say("Данные подключения удалены с телефона.", ACCENT);
                                            })
                                    .show();
                        })
                .setPositiveButton("Отвязать",
                        (d, w) -> {
                            MacClient selected = mac;
                            perform(
                                    ()
                                            -> {
                                        try {
                                            selected.request("DELETE", "/v1/device", null);
                                        } catch (MacClient.ApiError e) {
                                            if (e.status != 401 && e.status != 403)
                                                throw e;
                                        }
                                        return true;
                                    },
                                    ignored -> {
                                        store.clear();
                                        mac = null;
                                        pairing("");
                                        say("Телефон отвязан.", ACCENT);
                                    });
                        })
                .show();
    }

    private interface Job<T> {
        T run() throws Exception;
    }
    private interface Result<T> {
        void done(T result);
    }
    private <T> void perform(Job<T> job, Result<T> result) {
        if (busy)
            return;
        busy = true;
        controls();
        network.execute(() -> {
            try {
                T value = job.run();
                runOnUiThread(() -> {
                    if (isFinishing() || isDestroyed())
                        return;
                    sending = false;
                    busy = false;
                    controls();
                    result.done(value);
                });
            } catch (Exception error) {
                runOnUiThread(() -> {
                    if (isFinishing() || isDestroyed())
                        return;
                    sending = false;
                    busy = false;
                    controls();
                    if (error instanceof MacClient.ApiError
                            && (((MacClient.ApiError) error).status == 401
                                    || ((MacClient.ApiError) error).status == 403)
                            && mac != null) {
                        store.clear();
                        mac = null;
                        pairing("");
                        say("Доступ отозван. Создайте новую ссылку на Mac.", WARN);
                    } else {
                        String message;
                        if (error instanceof SSLException)
                            message = "Сертификат Mac не подтверждён. Проверьте ссылку подключения.";
                        else if (error instanceof MacClient.ApiError) {
                            int code = ((MacClient.ApiError) error).status;
                            if (code == 429)
                                message = "Слишком много запросов. Повторите позже.";
                            else if (mac == null)
                                message = "Mac отклонил ссылку. Создайте новую в его настройках.";
                            else
                                message = "Mac отклонил запрос. Проверьте данные и повторите.";
                        } else
                            message = "Нет связи с Mac. Проверьте, что он включён, и подключитесь к его сети.";
                        say(message, WARN);
                        if (mac != null && feedback.getText().toString().equals("Сохраняю…"))
                            feedback("Сохранение не подтверждено. Повторите отправку.", WARN);
                    }
                });
            }
        });
    }
    private void controls() {
        if (mac == null) {
            invitation.setEnabled(!busy);
            paste.setEnabled(!busy);
            showHost();
        } else {
            for (View view : new View[] {refreshButton, send, forget}) view.setEnabled(!busy);
            for (View view : new View[] {draft, task, note}) view.setEnabled(!sending);
        }
    }
}
