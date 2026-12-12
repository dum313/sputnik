package app.sputnik.companion;

import android.content.Context;
import android.content.SharedPreferences;
import android.util.Base64;
import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.time.OffsetDateTime;
import java.util.UUID;
import org.json.JSONArray;
import org.json.JSONObject;

/** Private snapshots belong to one authorization. Pending edits belong to their original Mac. */
final class OfflineDayStore {
    private static final String PATH = "/v1/offline-day";
    private static long lastAttempt;
    private static String lastBinding = "";

    private static SharedPreferences cache(Context c) {
        return c.getSharedPreferences("offline-day-cache", Context.MODE_PRIVATE);
    }
    private static SharedPreferences pending(Context c) {
        return c.getSharedPreferences("offline-day-actions", Context.MODE_PRIVATE);
    }
    private static byte[] aad(String owner, String key) {
        return ("offline-day/v1/" + owner + "/" + key).getBytes(StandardCharsets.UTF_8);
    }
    private static JSONObject read(SharedPreferences prefs, String owner, String key) throws Exception {
        String stored = prefs.getString(key, null);
        if (stored == null) return new JSONObject();
        byte[] sealed = Base64.decode(stored, Base64.NO_WRAP);
        return new JSONObject(new String(DeviceStore.decrypt(sealed, aad(owner, key)), StandardCharsets.UTF_8));
    }
    private static void write(SharedPreferences prefs, String owner, String key, JSONObject value) throws Exception {
        byte[] sealed = DeviceStore.encrypt(value.toString().getBytes(StandardCharsets.UTF_8), aad(owner, key));
        if (!prefs.edit().putString(key, Base64.encodeToString(sealed, Base64.NO_WRAP)).commit())
            throw new IOException("Не удалось сохранить на телефоне.");
    }
    static synchronized void onUnpair(Context c) {
        OfflineDayPages.erase(c);
        cache(c).edit().clear().commit();
        lastBinding = ""; lastAttempt = 0;
    }
    private static void check(Context c, MacClient mac) throws Exception {
        if (!SyncService.stillPaired(c, mac)) throw new IOException("Привязка к Mac изменилась.");
    }
    private static String binding(Context c, MacClient mac) throws Exception {
        check(c, mac);
        String value = NextWidget.binding(mac);
        SharedPreferences file = cache(c);
        if (!value.equals(file.getString("binding", ""))) {
            OfflineDayPages.erase(c);
            if (!file.edit().clear().putString("binding", value).commit()) throw new IOException();
        }
        return value;
    }
    static synchronized boolean hasSnapshot(Context c, MacClient mac) {
        try {
            SharedPreferences stored = cache(c);
            return mac != null && stored.contains("day") && NextWidget.binding(mac).equals(stored.getString("binding", ""));
        } catch (Exception unavailable) {
            return false;
        }
    }
    static synchronized JSONObject cached(Context c, MacClient mac, String key) throws Exception {
        return read(cache(c), binding(c, mac), key);
    }
    static synchronized void put(Context c, MacClient mac, String key, JSONObject data) throws Exception {
        write(cache(c), binding(c, mac), key, data);
    }
    static synchronized JSONArray queue(Context c, MacClient mac) throws Exception {
        check(c, mac);
        JSONArray values = read(pending(c), mac.pin, mac.pin).optJSONArray("items");
        return values == null ? new JSONArray() : values;
    }
    private static void saveQueue(Context c, MacClient mac, JSONArray queue) throws Exception {
        write(pending(c), mac.pin, mac.pin, new JSONObject().put("items", queue));
    }
    static synchronized void enqueue(Context c, MacClient mac, JSONObject action) throws Exception {
        JSONArray queue = queue(c, mac);
        if ("done".equals(action.getString("action")) || "repeat_skip".equals(action.getString("action"))) {
            for (int i = 0; i < queue.length(); i++) {
                JSONObject old = queue.getJSONObject(i);
                if (!old.has("error") && !"repeat_checks".equals(old.optString("action")) && action.optString("id").equals(old.optString("id"))
                        && action.optString("version").equals(old.optString("version"))) return;
            }
        }
        queue.put(action.put("request_id", UUID.randomUUID().toString()).put("captured_at", OffsetDateTime.now().toString()));
        saveQueue(c, mac, queue);
        refresh(c);
    }
    static synchronized void settle(Context c, MacClient mac, String requestId, String error) throws Exception {
        JSONArray queue = queue(c, mac);
        for (int i = 0; i < queue.length(); i++) {
            JSONObject row = queue.getJSONObject(i);
            if (requestId.equals(row.getString("request_id"))) {
                if (error == null) queue.remove(i);
                else row.put("error", error);
                saveQueue(c, mac, queue);
                return;
            }
        }
    }
    static synchronized void refresh(Context c) {
        lastAttempt = 0;
        SyncService.request(c);
    }
    private static synchronized boolean due(MacClient mac) throws Exception {
        long now = android.os.SystemClock.elapsedRealtime();
        String account = NextWidget.binding(mac);
        if (account.equals(lastBinding) && lastAttempt != 0 && now - lastAttempt < 60000) return false;
        lastBinding = account; lastAttempt = now;
        return true;
    }

    static boolean sync(Context c, MacClient mac) throws Exception {
        JSONArray pending = queue(c, mac);
        boolean hasPending = false;
        for (int i = 0; i < pending.length(); i++) hasPending |= !pending.getJSONObject(i).has("error");
        if (!due(mac) && !hasPending) return true;
        JSONObject day;
        try {
            day = mac.request("GET", PATH, null);
        } catch (MacClient.ApiError error) {
            if (error.status == 404) return true;  // Записи дождутся обновления Mac.
            throw error;
        }
        if (!day.has("tasks") || !day.has("updated_at")) throw new IOException();
        put(c, mac, "day", day);
        boolean completed = false;
        int delivered = 0;
        for (int i = 0; i < pending.length(); i++) {
            JSONObject action = pending.getJSONObject(i);
            if (action.has("error")) continue;
            if (++delivered > 20) return false;
            check(c, mac);
            String errorText = null;
            try {
                if (!mac.request("POST", PATH, action).getBoolean("ok")) throw new IOException();
                completed |= "done".equals(action.getString("action")) || action.getString("action").startsWith("repeat_");
            } catch (MacClient.ApiError failure) {
                if (failure.status == 404 || failure.status == 409)
                    errorText = "Запись изменилась или удалена на Mac. Проверьте актуальный план.";
                else if (failure.status == 400 || failure.status == 413)
                    errorText = "Mac не принял запись. Её текст сохранён здесь.";
                else throw failure;
            }
            settle(c, mac, action.getString("request_id"), errorText);
        }
        if (completed) put(c, mac, "day", mac.request("GET", PATH, null));
        JSONObject meetings = mac.request("POST", PATH, new JSONObject().put("action", "meetings"));
        if ("unavailable".equals(meetings.getString("calendar"))) {
            JSONObject previous = cached(c, mac, "meetings");
            if (previous.has("meetings")) meetings = previous.put("calendar", "unavailable");
        }
        put(c, mac, "meetings", meetings);
        return true;
    }

    static JSONArray find(Context c, MacClient mac, String query) throws Exception {
        check(c, mac);
        JSONArray found = mac.request("POST", PATH, new JSONObject().put("action", "search").put("query", query))
                .getJSONArray("documents");
        check(c, mac);
        return found;
    }

    static void download(Context c, MacClient mac, JSONObject doc) throws Exception {
        String id = doc.getString("id");
        if (!id.matches("[0-9a-f]{64}")) throw new IOException();
        StringBuilder text = new StringBuilder();
        int first = 1;
        while (true) {
            check(c, mac);
            JSONObject page = mac.request("POST", PATH,
                    new JSONObject().put("action", "material").put("id", id).put("first", first));
            JSONArray parts = page.getJSONArray("parts");
            if (parts.length() == 0) throw new IOException();
            for (int i = 0; i < parts.length(); i++) {
                JSONObject part = parts.getJSONObject(i);
                String passage = part.getString("original");
                if (!passage.isEmpty()) text.append(part.getString("label")).append("\n").append(passage).append("\n\n");
            }
            if (text.length() > 1_000_000) throw new IOException("Текст длиннее миллиона знаков. Выберите меньший документ.");
            if (page.isNull("next")) break;
            int next = page.getInt("next");
            if (next != first + parts.length()) throw new IOException();
            first = next;
        }
        if (text.length() == 0) throw new IOException("В этом документе пока нет распознанного текста.");
        synchronized (OfflineDayStore.class) {
            put(c, mac, "doc-" + id, new JSONObject().put("text", text.toString()));
            JSONObject names = cached(c, mac, "materials");
            put(c, mac, "materials", names.put(id, doc.getString("title")));
        }
    }
    static synchronized void forgetDocument(Context c, MacClient mac, String id) throws Exception {
        JSONObject names = cached(c, mac, "materials"); names.remove(id);
        put(c, mac, "materials", names);
        if (!cache(c).edit().remove("doc-" + id).commit()) throw new IOException();
    }
}
