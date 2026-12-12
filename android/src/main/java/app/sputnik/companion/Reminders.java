package app.sputnik.companion;

import android.Manifest;
import android.app.Activity;
import android.app.AlarmManager;
import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.content.Context;
import android.content.Intent;
import android.content.pm.PackageManager;
import android.net.Uri;
import android.os.Build;
import android.provider.Settings;
import android.util.AtomicFile;
import android.widget.Toast;
import java.io.File;
import java.io.FileOutputStream;
import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.util.HashSet;
import java.util.Iterator;
import java.util.Set;
import java.util.UUID;
import org.json.JSONArray;
import org.json.JSONObject;

/** Сроки и нажатия на уведомления сохраняются одной транзакцией в приватном профиле телефона. */
final class Reminders {
    static final int PERMISSION_REQUEST = 7260;
    static final String TICK = "app.sputnik.companion.REMINDER_TICK";
    static final String DONE = "app.sputnik.companion.REMINDER_DONE";
    static final String LATER = "app.sputnik.companion.REMINDER_LATER";
    private static final Object LOCAL = new Object();
    private static final Object NETWORK = new Object();
    private static final String CHANNEL = "sputnik-deadlines";
    private static final int NOTE_ID = 1;
    private static final byte[] AAD = "sputnik-reminders-v1".getBytes(StandardCharsets.UTF_8);

    private Reminders() {}

    private static AtomicFile file(Context c) {
        return new AtomicFile(new File(c.getNoBackupFilesDir(), "deadlines.bin"));
    }

    private static JSONObject read(Context c) throws Exception {
        AtomicFile file = file(c);
        try {
            byte[] raw = DeviceStore.decrypt(file.readFully(), AAD);
            return new JSONObject(new String(raw, StandardCharsets.UTF_8));
        } catch (java.io.FileNotFoundException missing) {
            return new JSONObject().put("items", new JSONObject()).put("actions", new JSONArray());
        }
    }

    private static void write(Context c, JSONObject state) throws Exception {
        byte[] sealed = DeviceStore.encrypt(state.toString().getBytes(StandardCharsets.UTF_8), AAD);
        AtomicFile file = file(c);
        FileOutputStream stream = file.startWrite();
        try {
            stream.write(sealed);
            file.finishWrite(stream);
        } catch (IOException err) {
            file.failWrite(stream);
            throw err;
        }
    }

    private static String tag(String id) { return "deadline-" + id; }

    private static NotificationManager notifications(Context c) {
        return c.getSystemService(NotificationManager.class);
    }

    private static NotificationChannel channel(Context c) {
        NotificationManager m = notifications(c);
        NotificationChannel channel = m.getNotificationChannel(CHANNEL);
        if (channel == null) {
            channel = new NotificationChannel(CHANNEL, "Сроки задач и договорённостей",
                    NotificationManager.IMPORTANCE_DEFAULT);
            channel.setLockscreenVisibility(Notification.VISIBILITY_PRIVATE);
            m.createNotificationChannel(channel);
        }
        return channel;
    }

    private static boolean allowed(Context c) {
        return (Build.VERSION.SDK_INT < 33 ||
                c.checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) == PackageManager.PERMISSION_GRANTED)
                && notifications(c).areNotificationsEnabled()
                && channel(c).getImportance() != NotificationManager.IMPORTANCE_NONE;
    }

    static void enable(Activity activity) {
        channel(activity);
        if (Build.VERSION.SDK_INT >= 33 && activity.checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS)
                != PackageManager.PERMISSION_GRANTED && (!activity.getPreferences(0).getBoolean("deadline_prompted", false)
                || activity.shouldShowRequestPermissionRationale(Manifest.permission.POST_NOTIFICATIONS))) {
            activity.getPreferences(0).edit().putBoolean("deadline_prompted", true).apply();
            activity.requestPermissions(new String[]{Manifest.permission.POST_NOTIFICATIONS}, PERMISSION_REQUEST);
            return;
        }
        if (!allowed(activity)) {
            Intent settings = new Intent(Settings.ACTION_CHANNEL_NOTIFICATION_SETTINGS)
                    .putExtra(Settings.EXTRA_APP_PACKAGE, activity.getPackageName())
                    .putExtra(Settings.EXTRA_CHANNEL_ID, CHANNEL);
            if (!notifications(activity).areNotificationsEnabled()) {
                settings.setAction(Settings.ACTION_APP_NOTIFICATION_SETTINGS);
            }
            activity.startActivity(settings);
            return;
        }
        refreshLocal(activity);
        SyncService.request(activity);
        Toast.makeText(activity, "Уведомления о сроках включены", Toast.LENGTH_SHORT).show();
    }

    static String status(Context c) {
        synchronized (LOCAL) {
            try {
                JSONObject state = read(c);
                int pending = state.getJSONArray("actions").length();
                String text = allowed(c) ? "Уведомления о сроках включены" : "Разрешите уведомления о сроках";
                if (pending > 0) text += " · Ждут передачи на Mac: " + pending;
                if (state.optBoolean("conflict")) text += " · На Mac изменился срок. Проверьте его в кабинете.";
                return text;
            } catch (Exception e) {
                return "Сроки на телефоне недоступны";
            }
        }
    }

    private static PendingIntent tick(Context c) {
        return PendingIntent.getBroadcast(c, 0, new Intent(c, ReminderReceiver.class).setAction(TICK),
                PendingIntent.FLAG_IMMUTABLE);
    }

    private static PendingIntent action(Context c, String kind, String id, String generation) {
        Uri uri = new Uri.Builder().scheme("sputnik-reminder").authority("action")
                .appendPath(id).appendPath(generation).build();
        return PendingIntent.getBroadcast(c, 0,
                new Intent(c, ReminderReceiver.class).setAction(kind).setData(uri), PendingIntent.FLAG_IMMUTABLE);
    }

    private static void show(Context c, String id, JSONObject row) throws Exception {
        PendingIntent open = PendingIntent.getActivity(c, 0,
                new Intent(c, MainActivity.class).setFlags(Intent.FLAG_ACTIVITY_CLEAR_TOP), PendingIntent.FLAG_IMMUTABLE);
        String title = "pledge".equals(row.optString("kind")) ? "Договорённость" : "Срок задачи";
        String text = row.getString("title"), generation = row.getString("generation");
        Notification.Builder note = new Notification.Builder(c, CHANNEL)
                .setSmallIcon(c.getApplicationInfo().icon).setContentTitle(title).setContentText(text)
                .setStyle(new Notification.BigTextStyle().bigText(text)).setOnlyAlertOnce(true)
                .setVisibility(Notification.VISIBILITY_PRIVATE).setCategory(Notification.CATEGORY_REMINDER)
                .setWhen(row.getLong("due_at") * 1000L).setShowWhen(true).setAutoCancel(true).setContentIntent(open)
                .addAction(new Notification.Action.Builder(null, "Сделано", action(c, DONE, id, generation)).build())
                .addAction(new Notification.Action.Builder(null, "Через час", action(c, LATER, id, generation)).build());
        notifications(c).notify(tag(id), NOTE_ID, note.build());
    }

    /** Вызывается под LOCAL. Сначала ставим уведомление, затем запоминаем его доставку. */
    private static void schedule(Context c, JSONObject state) throws Exception {
        AlarmManager alarms = c.getSystemService(AlarmManager.class);
        long next = Long.MAX_VALUE, now = System.currentTimeMillis() / 1000L;
        JSONObject items = state.getJSONObject("items");
        boolean enabled = allowed(c);
        boolean changed = false;
        for (Iterator<String> keys = items.keys(); keys.hasNext();) {
            String id = keys.next();
            JSONObject row = items.getJSONObject(id);
            if (!enabled || row.optBoolean("done") || row.optBoolean("shown")) continue;
            long due = row.getLong("due_at");
            if (due <= now) {
                show(c, id, row);
                row.put("shown", true);
                changed = true;
            } else {
                next = Math.min(next, due);
            }
        }
        if (changed) write(c, state);
        if (next == Long.MAX_VALUE) alarms.cancel(tick(c));
        else alarms.setAndAllowWhileIdle(AlarmManager.RTC_WAKEUP, next * 1000L, tick(c));
    }

    static void refreshLocal(Context c) {
        synchronized (LOCAL) {
            try {
                MacClient mac = new DeviceStore(c).load();
                JSONObject state = read(c);
                if (mac != null && mac.pin.equals(state.optString("pin"))) schedule(c, state);
                else if (state.has("pin")) onUnpair(c);
            } catch (Exception ignored) {
                // Диск или Keystore могут быть недоступны до разблокировки телефона.
            }
        }
    }

    static void onUnpair(Context c) {
        synchronized (LOCAL) {
            try {
                // Все уведомления этого канала принадлежат текущей привязке.
                for (android.service.notification.StatusBarNotification active : notifications(c).getActiveNotifications()) {
                    if (CHANNEL.equals(active.getNotification().getChannelId()))
                        notifications(c).cancel(active.getTag(), active.getId());
                }
            } finally {
                c.getSystemService(AlarmManager.class).cancel(tick(c));
                file(c).delete();
            }
        }
    }

    static void apply(Context c, Intent intent) throws Exception {
        Uri data = intent.getData();
        if (data == null || data.getPathSegments().size() != 2) return;
        String id = data.getPathSegments().get(0), generation = data.getPathSegments().get(1);
        synchronized (LOCAL) {
            MacClient mac = new DeviceStore(c).load();
            JSONObject state = read(c);
            JSONObject row = state.getJSONObject("items").optJSONObject(id);
            if (mac == null || !mac.pin.equals(state.optString("pin")) || row == null
                    || !generation.equals(row.getString("generation")) || !row.optBoolean("shown")
                    || row.optBoolean("done")) return;
            boolean done = DONE.equals(intent.getAction());
            JSONObject change = new JSONObject().put("request_id", UUID.randomUUID().toString())
                    .put("id", id).put("version", row.getString("version")).put("action", done ? "done" : "snooze");
            if (done) {
                row.put("done", true);
                change.put("captured_at", java.time.OffsetDateTime.now().toString());
            }
            else {
                long due = System.currentTimeMillis() / 1000L + 3600L;
                row.put("due_at", due);
                change.put("snooze_until", due);
            }
            row.put("shown", false).put("generation", UUID.randomUUID().toString());
            state.getJSONArray("actions").put(change);
            write(c, state);
            notifications(c).cancel(tag(id), NOTE_ID);
            schedule(c, state);
        }
        SyncService.request(c);
    }

    private static void reconcile(Context c, JSONObject state, JSONArray fresh) throws Exception {
        JSONObject rows = state.getJSONObject("items");
        JSONArray actions = state.getJSONArray("actions");
        Set<String> pending = new HashSet<>();
        for (int i = 0; i < actions.length(); i++) pending.add(actions.getJSONObject(i).getString("id"));
        JSONObject merged = new JSONObject();
        for (int i = 0; i < fresh.length(); i++) {
            JSONObject item = fresh.getJSONObject(i);
            String id = item.getString("id");
            String title = item.getString("title"), version = item.getString("version");
            long due = item.getLong("due_at");
            if (id.isEmpty() || title.isEmpty() || version.isEmpty() || merged.has(id)
                    || due <= 0 || due > 253402300799L) throw new IOException("Некорректный срок");
            JSONObject old = rows.optJSONObject(id);
            if (old != null && pending.contains(id)) {
                merged.put(id, old);
                continue;
            }
            JSONObject row = new JSONObject().put("title", title).put("version", version).put("due_at", due)
                    .put("kind", item.optString("kind"));
            boolean same = old != null && old.getLong("due_at") == due
                    && version.equals(old.getString("version"));
            row.put("generation", same ? old.getString("generation") : UUID.randomUUID().toString())
                    .put("shown", same && old.optBoolean("shown"));
            merged.put(id, row);
        }
        for (Iterator<String> keys = rows.keys(); keys.hasNext();) {
            String id = keys.next();
            if (!merged.has(id) && pending.contains(id)) merged.put(id, rows.getJSONObject(id));
        }
        state.put("items", merged);
        write(c, state);
        for (Iterator<String> keys = rows.keys(); keys.hasNext();) {
            String id = keys.next();
            if (!merged.has(id) || !merged.getJSONObject(id).getString("generation")
                    .equals(rows.getJSONObject(id).getString("generation"))) notifications(c).cancel(tag(id), NOTE_ID);
        }
        schedule(c, state);
    }

    private static void acknowledge(Context c, JSONObject state, JSONObject sent, JSONObject result) throws Exception {
        JSONArray actions = state.getJSONArray("actions");
        if (actions.length() == 0 || !actions.getJSONObject(0).getString("request_id")
                .equals(sent.getString("request_id"))) return;
        String id = sent.getString("id");
        actions.remove(0);
        JSONObject row = state.getJSONObject("items").optJSONObject(id);
        if (result == null) {
            // Чужая правка или удаление: зависимые нажатия нельзя применять поверх неё.
            for (int i = actions.length() - 1; i >= 0; i--)
                if (id.equals(actions.getJSONObject(i).getString("id"))) actions.remove(i);
            state.getJSONObject("items").remove(id);
            state.put("conflict", true);
        } else {
            String version = result.getString("version");
            if (row != null) row.put("version", version);
            boolean dependent = false;
            for (int i = 0; i < actions.length(); i++) {
                JSONObject next = actions.getJSONObject(i);
                if (id.equals(next.getString("id"))) {
                    next.put("version", version);
                    dependent = true;
                    break;
                }
            }
            if (row != null && !dependent && !result.isNull("due_at"))
                row.put("due_at", result.getLong("due_at"));
        }
        write(c, state);
        schedule(c, state);
        if (result == null) notifications(c).cancel(tag(id), NOTE_ID);
    }

    static void sync(Context c, MacClient mac) throws Exception {
        synchronized (NETWORK) {
            synchronized (LOCAL) {
                if (!SyncService.stillPaired(c, mac)) return;
                JSONObject state = read(c);
                if (state.has("pin") && !mac.pin.equals(state.getString("pin"))) onUnpair(c);
            }
            while (true) {
                JSONObject change;
                synchronized (LOCAL) {
                    if (!SyncService.stillPaired(c, mac)) return;
                    change = read(c).getJSONArray("actions").optJSONObject(0);
                }
                if (change == null) break;
                JSONObject result;
                try {
                    result = mac.request("POST", "/v1/reminder-action", change);
                    if (!result.getBoolean("ok") || !result.has("version")) throw new IOException("Нет подтверждения");
                } catch (MacClient.ApiError err) {
                    if (err.status != 404 && err.status != 409) throw err;
                    if (err.status == 404) {
                        // Старый Mac тоже отвечает 404. Сначала подтвердим поддержку этого API.
                        try { mac.request("GET", "/v1/reminders", null); }
                        catch (MacClient.ApiError missing) { if (missing.status == 404) return; throw missing; }
                    }
                    result = null;
                }
                synchronized (LOCAL) {
                    if (SyncService.stillPaired(c, mac)) acknowledge(c, read(c), change, result);
                }
            }
            if (!allowed(c)) return;
            JSONArray snapshot;
            try {
                snapshot = new JSONArray();
                long after = 0;
                do {
                    String path = after == 0 ? "/v1/reminders" : "/v1/reminders?after=" + after;
                    JSONObject page = mac.request("GET", path, null);
                    JSONArray rows = page.getJSONArray("items");
                    for (int i = 0; i < rows.length(); i++) snapshot.put(rows.getJSONObject(i));
                    long next = page.optLong("next_after", 0);
                    if (next != 0 && next <= after) throw new IOException("Неверная страница сроков");
                    after = next;
                } while (after != 0);
            } catch (MacClient.ApiError err) {
                if (err.status == 404) return; // Mac обновляется отдельно от APK.
                throw err;
            }
            synchronized (LOCAL) {
                if (!SyncService.stillPaired(c, mac)) return;
                JSONObject state = read(c).put("pin", mac.pin);
                reconcile(c, state, snapshot);
            }
        }
    }
}
