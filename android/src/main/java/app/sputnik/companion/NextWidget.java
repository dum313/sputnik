package app.sputnik.companion;

import android.app.PendingIntent;
import android.appwidget.AppWidgetManager;
import android.appwidget.AppWidgetProvider;
import android.content.ComponentName;
import android.content.Context;
import android.content.Intent;
import android.content.SharedPreferences;
import android.net.Uri;
import android.util.Base64;
import android.widget.RemoteViews;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.text.SimpleDateFormat;
import java.util.Date;
import java.util.Locale;
import org.json.JSONObject;

public final class NextWidget extends AppWidgetProvider {
    private static final String REFRESH = "app.sputnik.companion.widget.REFRESH";
    private static final int FLAGS = PendingIntent.FLAG_UPDATE_CURRENT | PendingIntent.FLAG_IMMUTABLE;

    @Override public void onUpdate(Context context, AppWidgetManager manager, int[] ids) {
        render(context);
        SyncService.request(context);
    }

    @Override public void onReceive(Context context, Intent intent) {
        if (REFRESH.equals(intent.getAction())) {
            SyncService.request(context);
            return;
        }
        super.onReceive(context, intent);
    }

    @Override public void onDisabled(Context context) {
        clear(context);
    }

    private static SharedPreferences storage(Context context) {
        return context.getSharedPreferences("next-widget", Context.MODE_PRIVATE);
    }

    private static int[] ids(Context context) {
        return AppWidgetManager.getInstance(context).getAppWidgetIds(new ComponentName(context, NextWidget.class));
    }

    static boolean canPin(Context context) {
        return AppWidgetManager.getInstance(context).isRequestPinAppWidgetSupported();
    }

    static boolean pin(Context context) {
        return canPin(context) && AppWidgetManager.getInstance(context)
                .requestPinAppWidget(new ComponentName(context, NextWidget.class), null, null);
    }

    static void refreshLocal(Context context) {
        render(context);
    }

    static String binding(MacClient mac) throws Exception {
        byte[] hash = MessageDigest.getInstance("SHA-256").digest(
                ("widget-v1/" + mac.pin + "/" + mac.token).getBytes(StandardCharsets.UTF_8));
        return Base64.encodeToString(hash, Base64.URL_SAFE | Base64.NO_WRAP | Base64.NO_PADDING);
    }

    static void sync(Context context, MacClient mac) throws Exception {
        if (ids(context).length == 0) return;
        JSONObject data;
        try {
            data = mac.request("GET", "/v1/widget-next", null);
        } catch (MacClient.ApiError failure) {
            if (failure.status == 404) return; // Mac до появления виджета.
            throw failure;
        }
        if (data.getLong("updated_at") <= 0 || !data.has("meeting") || !data.has("task") || !data.has("pledge"))
            return;
        synchronized (NextWidget.class) {
            if (ids(context).length == 0 || !SyncService.stillPaired(context, mac)) return;
            byte[] sealed = DeviceStore.encrypt(data.toString().getBytes(StandardCharsets.UTF_8),
                    binding(mac).getBytes(StandardCharsets.UTF_8));
            if (!storage(context).edit().putString("sealed", Base64.encodeToString(sealed, Base64.NO_WRAP)).commit())
                throw new java.io.IOException("Не удалось сохранить виджет.");
            render(context);
        }
    }

    static synchronized void clear(Context context) {
        storage(context).edit().clear().commit();
        render(context);
    }

    private static String time(long seconds) {
        return new SimpleDateFormat("dd.MM HH:mm", Locale.getDefault()).format(new Date(seconds * 1000));
    }

    private static synchronized void render(Context context) {
        int[] active = ids(context);
        if (active.length == 0) return;
        String account = null;
        JSONObject data = null;
        try {
            MacClient mac = new DeviceStore(context).load();
            if (mac != null) {
                account = binding(mac);
                String saved = storage(context).getString("sealed", null);
                if (saved != null) {
                    byte[] raw = DeviceStore.decrypt(Base64.decode(saved, Base64.NO_WRAP),
                            account.getBytes(StandardCharsets.UTF_8));
                    data = new JSONObject(new String(raw, StandardCharsets.UTF_8));
                }
            }
        } catch (Exception unavailable) {
            // Смена привязки или недоступный KeyStore: скрываем старое содержимое.
        }
        RemoteViews views = new RemoteViews(context.getPackageName(), R.layout.next_widget);
        Intent main = new Intent(context, MainActivity.class);
        PendingIntent openApp = PendingIntent.getActivity(context, 0, main, FLAGS);
        views.setOnClickPendingIntent(R.id.widget_body, openApp);
        Intent refresh = new Intent(context, NextWidget.class).setAction(REFRESH);
        views.setOnClickPendingIntent(R.id.widget_refresh, account == null ? openApp :
                PendingIntent.getBroadcast(context, 0, refresh, FLAGS));
        String calendar = data == null ? "" : data.optString("calendar");
        String emptyMeeting = "unconfigured".equals(calendar) ? "Календарь не подключён"
                : "unavailable".equals(calendar) ? "Календарь недоступен" : "Нет встреч в ближайшие 30 дней";
        row(context, views, account, data, "meeting", R.id.meeting_row, R.id.meeting_text, emptyMeeting, openApp);
        row(context, views, account, data, "task", R.id.task_row, R.id.task_text, "Нет открытых задач", openApp);
        row(context, views, account, data, "pledge", R.id.pledge_row, R.id.pledge_text, "Нет просроченных", openApp);
        views.setTextViewText(R.id.widget_updated, data != null ? "Обновлено " + time(data.optLong("updated_at"))
                : account == null ? "Подключите Mac в Спутнике" : "Ожидаем первого обновления с Mac");
        AppWidgetManager.getInstance(context).updateAppWidget(active, views);
    }

    private static void row(Context context, RemoteViews views, String account, JSONObject data, String kind,
                            int rowId, int textId, String empty, PendingIntent openApp) {
        JSONObject item = data == null ? null : data.optJSONObject(kind);
        if (item == null || item.optString("id").isEmpty()) {
            views.setTextViewText(textId, data == null ? "—" : empty);
            views.setOnClickPendingIntent(rowId, openApp);
            return;
        }
        long at = item.optLong("at", 0);
        views.setTextViewText(textId, (at > 0 ? time(at) + " · " : "") + item.optString("title"));
        Uri.Builder uri = new Uri.Builder().scheme("sputnik-widget").authority("card")
                .appendPath(account).appendQueryParameter("widget", kind).appendQueryParameter("id", item.optString("id"));
        if ("meeting".equals(kind)) uri.appendQueryParameter("source", item.optString("source"));
        Intent open = new Intent(context, CabinetActivity.class).setData(uri.build());
        views.setOnClickPendingIntent(rowId, PendingIntent.getActivity(context, 0, open, FLAGS));
    }
}
