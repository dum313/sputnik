package app.sputnik.companion;

import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;
import android.widget.Toast;

/** Системные события пересчитывают будильник, действия пользователя записываются до выхода. */
public final class ReminderReceiver extends BroadcastReceiver {
    @Override public void onReceive(Context context, Intent intent) {
        String action = intent.getAction();
        if (Reminders.DONE.equals(action) || Reminders.LATER.equals(action)) {
            try {
                Reminders.apply(context, intent);
            } catch (Exception err) {
                Toast.makeText(context, "Не удалось сохранить действие на телефоне. Повторите.",
                        Toast.LENGTH_LONG).show();
            }
            return;
        }
        Reminders.refreshLocal(context);
        if (Intent.ACTION_BOOT_COMPLETED.equals(action) || Intent.ACTION_MY_PACKAGE_REPLACED.equals(action)
                || Intent.ACTION_TIMEZONE_CHANGED.equals(action) || Intent.ACTION_TIME_CHANGED.equals(action))
            SyncService.request(context);
    }
}
