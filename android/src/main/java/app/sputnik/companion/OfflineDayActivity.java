package app.sputnik.companion;

import android.app.Activity;
import android.app.AlertDialog;
import android.graphics.Typeface;
import android.os.Bundle;
import android.text.InputFilter;
import android.view.WindowManager;
import android.widget.*;
import java.io.IOException;
import java.time.OffsetDateTime;
import java.time.format.DateTimeFormatter;
import java.util.Iterator;
import org.json.JSONArray;
import org.json.JSONObject;

/** Native day view: opening a cached card never requires a connection to the Mac. */
public final class OfflineDayActivity extends Activity {
    private LinearLayout page;
    private MacClient mac;
    private final Runnable observer = this::render;
    private static final DateTimeFormatter WHEN = DateTimeFormatter.ofPattern("dd.MM HH:mm");

    @Override public void onCreate(Bundle state) {
        super.onCreate(state);
        getWindow().addFlags(WindowManager.LayoutParams.FLAG_SECURE);
        ScrollView scroll = new ScrollView(this);
        int pad = (int)(16 * getResources().getDisplayMetrics().density);
        scroll.setOnApplyWindowInsetsListener((v, insets) -> {
            v.setPadding(insets.getSystemWindowInsetLeft(), insets.getSystemWindowInsetTop(),
                         insets.getSystemWindowInsetRight(), insets.getSystemWindowInsetBottom());
            return insets;
        });
        page = column();
        page.setPadding(pad, pad, pad, pad);
        scroll.addView(page);
        setContentView(scroll);
        try { mac = new DeviceStore(this).load(); } catch (Exception ignored) { mac = null; }
        if (mac == null) { finish(); return; }
        OfflineDayStore.refresh(this);
    }

    @Override public void onResume() {
        super.onResume();
        SyncService.observe(observer, true);
        render();
    }
    @Override public void onPause() {
        SyncService.observe(observer, false);
        super.onPause();
    }

    private LinearLayout column() {
        LinearLayout box = new LinearLayout(this);
        box.setOrientation(LinearLayout.VERTICAL);
        return box;
    }
    private TextView text(LinearLayout box, String value, boolean heading) {
        TextView label = new TextView(this);
        label.setText(value);
        label.setTextSize(heading ? 20 : 16);
        label.setPadding(0, heading ? 20 : 8, 0, 8);
        if (heading) label.setTypeface(Typeface.DEFAULT, Typeface.BOLD);
        box.addView(label);
        return label;
    }
    private void button(LinearLayout box, String title, Runnable action) {
        Button b = new Button(this);
        b.setAllCaps(false);
        b.setText(title);
        b.setOnClickListener(v -> action.run());
        box.addView(b);
    }
    private void toast(String msg) { Toast.makeText(this, msg, Toast.LENGTH_LONG).show(); }
    private static String when(String raw) {
        try { return OffsetDateTime.parse(raw).format(WHEN); }
        catch (RuntimeException ignored) { return raw; }
    }

    private void render() {
        if (mac == null || isFinishing() || isDestroyed()) return;
        page.removeAllViews();
        text(page, "Мой день без Mac", true);
        try {
            if (!SyncService.stillPaired(this, mac)) { finish(); return; }
            JSONObject day = OfflineDayStore.cached(this, mac, "day");
            JSONObject agenda = OfflineDayStore.cached(this, mac, "meetings");
            JSONObject materials = OfflineDayStore.cached(this, mac, "materials");
            JSONArray queue = OfflineDayStore.queue(this, mac);
            text(page, day.has("updated_at") ? "План на " + day.getString("date") + " · Сохранён " + when(day.getString("updated_at"))
                    : "Для первого сохранения плана подключитесь к Mac.", false);
            button(page, "Обновить с Mac", () -> { OfflineDayStore.refresh(this); toast("Запрошено обновление"); });
            button(page, "Записать итог дня", () -> compose(""));
            if (queue.length() > 0) {
                text(page, "Действия на телефоне", true);
                for (int i = 0; i < queue.length(); i++) {
                    JSONObject item = queue.getJSONObject(i);
                    String title = item.optString("text", item.optString("title"));
                    if (!item.has("error")) text(page, "Ожидает доставки · " + title, false);
                    else {
                        text(page, title + "\n" + item.getString("error"), false).setTextIsSelectable(true);
                        button(page, "Убрать из очереди", () -> discard(item));
                    }
                }
            }
            if (agenda.has("calendar")) {
                text(page, "Ближайшие встречи", true);
                JSONArray meetings = agenda.getJSONArray("meetings");
                if ("unavailable".equals(agenda.optString("calendar")))
                    text(page, "Календарь недоступен. Последний снимок " + when(agenda.optString("updated_at")), false);
                else if (meetings.length() == 0)
                    text(page, "unconfigured".equals(agenda.optString("calendar")) ? "Календарь не подключён." : "В ближайшую неделю встреч нет.", false);
                for (int i = 0; i < meetings.length(); i++) {
                    JSONObject meeting = meetings.getJSONObject(i);
                    button(page, when(meeting.getString("start")) + " · " + meeting.getString("title"), () -> meeting(meeting));
                }
            }
            text(page, "Материалы на телефоне", true);
            for (Iterator<String> ids = materials.keys(); ids.hasNext();) {
                String id = ids.next(), title = materials.getString(id);
                button(page, title, () -> openDocument(id, title));
            }
            button(page, "Выбрать материал на Mac", this::search);
            JSONObject images = OfflineDayStore.cached(this, mac, "pages");
            for (Iterator<String> keys = images.keys(); keys.hasNext();) {
                String key = keys.next(), title = images.getString(key);
                button(page, title, () -> OfflineDayPages.open(this, mac, key, title, observer));
            }
            button(page, "Сохранить страницу из входящих", () -> OfflineDayPages.choose(this, mac, observer));
            if (!day.has("tasks")) return;
            text(page, "Задачи", true);
            JSONArray tasks = day.getJSONArray("tasks");
            if (tasks.length() == 0) text(page, "На сегодня открытых задач нет.", false);
            for (int i = 0; i < tasks.length(); i++) {
                JSONObject task = tasks.getJSONObject(i);
                boolean queued = false;
                for (int j = 0; j < queue.length(); j++) {
                    JSONObject row = queue.getJSONObject(j);
                    if (!row.has("error") && !"repeat_checks".equals(row.optString("action")) && task.getString("id").equals(row.optString("id"))
                            && task.getString("version").equals(row.optString("version"))) { queued = true; break; }
                }
                if (queued) continue;
                String due = task.optString("due");
                button(page, task.getString("title") + (due.isEmpty() ? "" : " · " + due), () -> {
                    if (task.has("repeat")) repeatTask(task); else complete(task);
                });
            }
            if (day.optBoolean("more_tasks")) text(page, "Показано задач: " + tasks.length() + ". Остальные доступны на Mac.", false);
        } catch (Exception error) {
            text(page, "Не удалось открыть сохранённый план.", false);
        }
    }

    private void repeatTask(JSONObject task) {
        try {
            JSONObject repeat = task.getJSONObject("repeat");
            JSONArray steps = repeat.getJSONArray("steps"), selected = repeat.getJSONArray("checked");
            JSONArray queue = OfflineDayStore.queue(this, mac);
            for (int i = 0; i < queue.length(); i++) {
                JSONObject pending = queue.getJSONObject(i);
                if (!pending.has("error") && "repeat_checks".equals(pending.optString("action"))
                        && task.getString("id").equals(pending.optString("id"))
                        && task.getString("version").equals(pending.optString("version")))
                    selected = pending.getJSONArray("checked");
            }
            final JSONArray before = selected;
            boolean[] checks = new boolean[steps.length()];
            String[] titles = new String[steps.length()];
            for (int i = 0; i < selected.length(); i++) checks[selected.getInt(i)] = true;
            for (int i = 0; i < titles.length; i++) titles[i] = steps.getString(i);
            AlertDialog.Builder dialog = new AlertDialog.Builder(this).setTitle(task.getString("title"));
            if (titles.length > 0)
                dialog.setMultiChoiceItems(titles, checks, (d, index, checked) -> checks[index] = checked);
            else dialog.setMessage("Текущее выполнение серии");
            dialog.setPositiveButton("Выполнено", (d,w) -> repeatChange(task, before, checks, "done"))
                    .setNeutralButton("Пропустить раз", (d,w) -> repeatChange(task, before, checks, "repeat_skip"))
                    .setNegativeButton(titles.length > 0 ? "Сохранить пункты" : "Закрыть",
                            (d,w) -> repeatChange(task, before, checks, "")).show();
        } catch (Exception error) { toast("Не удалось открыть чек-лист."); }
    }

    private void repeatChange(JSONObject task, JSONArray before, boolean[] checks, String action) {
        try {
            JSONArray after = new JSONArray();
            for (int i = 0; i < checks.length; i++) if (checks[i]) after.put(i);
            if (!before.toString().equals(after.toString())) {
                JSONObject update = new JSONObject().put("id", task.getString("id")).put("title", task.getString("title"))
                        .put("version", task.getString("version")).put("action", "repeat_checks")
                        .put("before", before).put("checked", after);
                OfflineDayStore.enqueue(this, mac, update);
            }
            if (!action.isEmpty()) {
                JSONObject change = new JSONObject().put("id", task.getString("id")).put("title", task.getString("title"))
                        .put("version", task.getString("version")).put("action", action);
                OfflineDayStore.enqueue(this, mac, change);
            }
            render();
        } catch (Exception failure) { toast("Не удалось сохранить отметку."); }
    }

    private void complete(JSONObject task) {
        new AlertDialog.Builder(this).setTitle(task.optString("title")).setMessage("Отметить задачу выполненной?")
                .setNegativeButton("Отмена", null).setPositiveButton("Выполнено", (d, w) -> {
                    try { OfflineDayStore.enqueue(this, mac, new JSONObject(task.toString()).put("action", "done")); render(); }
                    catch (Exception failure) { toast("Не удалось сохранить отметку."); }
                }).show();
    }

    private void compose(String meeting) {
        EditText editor = new EditText(this);
        editor.setHint("Что решили и что дальше?");
        editor.setMinLines(3);
        editor.setFilters(new InputFilter[]{new InputFilter.LengthFilter(4000)});
        AlertDialog dialog = new AlertDialog.Builder(this).setTitle(meeting.isEmpty() ? "Итог дня" : "Итог встречи")
                .setView(editor).setNegativeButton("Отмена", null).setPositiveButton("Сохранить", null).create();
        dialog.setOnShowListener(d -> dialog.getButton(AlertDialog.BUTTON_POSITIVE).setOnClickListener(v -> {
            String value = editor.getText().toString().trim();
            if (value.isEmpty()) { editor.setError("Введите итог."); return; }
            try {
                OfflineDayStore.enqueue(this, mac, new JSONObject().put("action", "note").put("meeting", meeting).put("text", value));
                dialog.dismiss(); render(); toast("Сохранено. После доставки итог появится во «Входящих».");
            } catch (Exception failure) { editor.setError("Не удалось сохранить. Повторите ещё раз."); }
        }));
        dialog.show();
    }
    private void discard(JSONObject action) {
        new AlertDialog.Builder(this).setTitle("Убрать отклонённое действие?")
                .setNegativeButton("Оставить", null).setPositiveButton("Убрать", (d,w) -> {
                    try { OfflineDayStore.settle(this, mac, action.getString("request_id"), null); render(); }
                    catch (Exception failure) { toast("Не удалось изменить очередь."); }
                }).show();
    }

    private void meeting(JSONObject event) {
        ScrollView scroll = new ScrollView(this); LinearLayout card = column(); scroll.addView(card);
        String title = event.optString("title");
        text(card, when(event.optString("start")) + " " + event.optString("location"), false);
        list(card, "Вопросы", event.optJSONArray("questions"));
        list(card, "Договорённости", event.optJSONArray("agreements"));
        list(card, "Связанные задачи", event.optJSONArray("tasks"));
        JSONArray docs = event.optJSONArray("documents");
        if (docs != null && docs.length() > 0) {
            text(card, "Материалы встречи", true);
            for (int i = 0; i < docs.length(); i++) {
                JSONObject doc = docs.optJSONObject(i);
                button(card, doc.optString("title"), () -> selectDocument(doc));
            }
        }
        new AlertDialog.Builder(this).setTitle(title).setView(scroll).setNegativeButton("Закрыть", null)
                .setPositiveButton("Записать итог", (d, w) -> compose(title)).show();
    }
    private void list(LinearLayout root, String title, JSONArray rows) {
        if (rows == null || rows.length() == 0) return;
        text(root, title, true);
        for (int i = 0; i < rows.length(); i++) text(root, rows.optString(i), false);
    }

    private void search() {
        EditText query = new EditText(this); query.setSingleLine(true); query.setHint("Слово из названия или текста");
        query.setFilters(new InputFilter[]{new InputFilter.LengthFilter(200)});
        new AlertDialog.Builder(this).setTitle("Найти материал на Mac").setView(query).setNegativeButton("Отмена", null)
                .setPositiveButton("Найти", (dialog, which) -> {
                    String wanted = query.getText().toString().trim(); if (wanted.isEmpty()) return;
                    toast("Ищу на Mac…");
                    new Thread(() -> {
                        try {
                            JSONArray matches = OfflineDayStore.find(this, mac, wanted);
                            String[] titles = new String[matches.length()];
                            for (int i = 0; i < titles.length; i++) titles[i] = matches.getJSONObject(i).getString("title");
                            runOnUiThread(() -> {
                                if (!active()) return;
                                if (titles.length == 0) { toast("В индексе Mac совпадений нет."); return; }
                                new AlertDialog.Builder(this).setTitle("Сохранить текст материала")
                                        .setItems(titles, (d, i) -> selectDocument(matches.optJSONObject(i)))
                                        .setNegativeButton("Отмена", null).show();
                            });
                        } catch (Exception failure) { showError("Поиск недоступен. Проверьте связь с Mac."); }
                    }, "offline-day-search").start();
                }).show();
    }
    private void selectDocument(JSONObject doc) {
        try {
            if (OfflineDayStore.cached(this, mac, "materials").has(doc.getString("id"))) {
                openDocument(doc.getString("id"), doc.getString("title")); return;
            }
        } catch (Exception failure) { toast("Не удалось прочитать сохранённые материалы."); return; }
        new AlertDialog.Builder(this).setTitle(doc.optString("title")).setMessage("Сохранить текст документа для чтения без Mac?")
                .setNegativeButton("Отмена", null).setPositiveButton("Сохранить текст", (d, w) -> {
                    toast("Получаю материал с Mac…");
                    new Thread(() -> {
                        try {
                            OfflineDayStore.download(this, mac, doc);
                            runOnUiThread(() -> { if (active()) { render(); toast("Материал доступен без Mac."); } });
                        } catch (Exception failure) {
                            showError(failure.getClass() == IOException.class && failure.getMessage() != null ?
                                    failure.getMessage() : "Не удалось сохранить материал. Проверьте связь и актуальность документа.");
                        }
                    }, "offline-day-document").start();
                }).show();
    }
    private boolean active() {
        try { return !isFinishing() && !isDestroyed() && SyncService.stillPaired(this, mac); }
        catch (Exception ignored) { return false; }
    }
    private void showError(String message) { runOnUiThread(() -> { if (active()) toast(message); }); }

    private void openDocument(String id, String title) {
        try {
            String content = OfflineDayStore.cached(this, mac, "doc-" + id).getString("text");
            // Pages keep Android's text layout and accessibility tree bounded for long documents.
            int step = 5000, pages = (content.length() + step - 1) / step;
            ScrollView scroll = new ScrollView(this); LinearLayout box = column(); scroll.addView(box);
            TextView counter = text(box, "", false);
            LinearLayout buttons = new LinearLayout(this); box.addView(buttons);
            TextView body = text(box, "", false); body.setTextIsSelectable(true);
            int[] position = {0};
            Runnable update = () -> {
                int offset = position[0] * step;
                body.setText(content.substring(offset, Math.min(content.length(), offset + step)));
                counter.setText("Часть " + (position[0] + 1) + " из " + pages);
                scroll.scrollTo(0, 0);
            };
            if (pages > 1) {
                button(buttons, "Назад", () -> { if (position[0] > 0) { position[0]--; update.run(); } });
                button(buttons, "Дальше", () -> { if (position[0] + 1 < pages) { position[0]++; update.run(); } });
            }
            update.run();
            new AlertDialog.Builder(this).setTitle(title).setView(scroll).setPositiveButton("Закрыть", null)
                    .setNeutralButton("Убрать с телефона", (d, w) -> {
                        try { OfflineDayStore.forgetDocument(this, mac, id); render(); }
                        catch (Exception failure) { toast("Не удалось убрать материал."); }
                    }).show();
        } catch (Exception failure) { toast("Не удалось открыть материал."); }
    }
}
