package app.sputnik.companion;

import android.Manifest;
import android.app.Activity;
import android.content.pm.PackageManager;
import android.media.AudioFormat;
import android.media.AudioRecord;
import android.media.MediaRecorder;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.os.SystemClock;
import android.view.View;
import android.view.WindowManager;
import android.widget.Button;
import android.widget.LinearLayout;
import android.widget.ScrollView;
import android.widget.TextView;
import java.io.ByteArrayOutputStream;
import java.io.File;
import java.io.IOException;
import java.text.DateFormat;
import java.time.OffsetDateTime;
import java.util.Date;
import java.util.UUID;

/** A foreground, push-to-start microphone for the user's own post-call memo. */
public final class VoiceActivity extends Activity {
    private final Handler main = new Handler(Looper.getMainLooper());
    private final Runnable observer = this::showQueue;
    private Button record, save, cancel;
    private TextView message;
    private LinearLayout records;
    private MacClient mac;
    private Session session;
    private boolean resumed, permissionStart;

    private static final class Session {
        final UUID id = UUID.randomUUID();
        final OffsetDateTime date = OffsetDateTime.now();
        final long started = SystemClock.elapsedRealtime();
        final MacClient owner;
        volatile boolean end, discard;
        byte[] unsaved;
        Session(MacClient owner) { this.owner = owner; }
    }

    @Override public void onCreate(Bundle state) {
        super.onCreate(state);
        getWindow().setFlags(WindowManager.LayoutParams.FLAG_SECURE, WindowManager.LayoutParams.FLAG_SECURE);
        setTitle("Голосовая заметка");
        ScrollView scroll = new ScrollView(this);
        LinearLayout layout = new LinearLayout(this);
        layout.setOrientation(LinearLayout.VERTICAL);
        int pad = (int)(16 * getResources().getDisplayMetrics().density);
        layout.setPadding(pad, pad, pad, pad);
        scroll.addView(layout);
        setContentView(scroll);
        TextView info = new TextView(this);
        info.setText("После звонка запишите своим голосом, о чём договорились. До двух минут. "
                + "При уходе с экрана запись сохранится. Когда Mac будет доступен, откройте «Входящие» для проверки расшифровки и задач.");
        layout.addView(info);
        message = new TextView(this);
        message.setPadding(0, pad, 0, pad);
        message.setAccessibilityLiveRegion(View.ACCESSIBILITY_LIVE_REGION_POLITE);
        layout.addView(message);
        record = button(layout, "Начать запись", () -> {
            if (checkSelfPermission(Manifest.permission.RECORD_AUDIO) == PackageManager.PERMISSION_GRANTED) {
                startRecording();
            } else {
                requestPermissions(new String[]{Manifest.permission.RECORD_AUDIO}, 1);
            }
        });
        save = button(layout, "Остановить и сохранить", () -> {
            if (session != null && session.unsaved != null) {
                Session active = session;
                byte[] recording = active.unsaved;
                active.unsaved = null;
                showSaving();
                new Thread(() -> persist(active, recording), "voice-save").start();
            } else if (session != null) {
                session.end = true;
                showSaving();
            }
        });
        cancel = button(layout, "Отменить запись", () -> {
            if (session == null) return;
            if (session.unsaved != null) {
                reset("Запись отменена.");
            } else {
                session.discard = true;
                session.end = true;
                save.setEnabled(false);
                cancel.setEnabled(false);
            }
        });
        records = new LinearLayout(this);
        records.setOrientation(LinearLayout.VERTICAL);
        layout.addView(records);
        reset("");
    }

    private Button button(LinearLayout parent, String label, Runnable action) {
        Button item = new Button(this);
        item.setText(label);
        item.setOnClickListener(v -> action.run());
        parent.addView(item);
        return item;
    }

    @Override public void onRequestPermissionsResult(int request, String[] permissions, int[] results) {
        super.onRequestPermissionsResult(request, permissions, results);
        if (request != 1) return;
        if (results.length > 0 && results[0] == PackageManager.PERMISSION_GRANTED) {
            if (resumed) startRecording();
            else permissionStart = true;
        } else {
            message.setText("Для голосовой заметки разрешите микрофон в настройках Android.");
        }
    }

    @Override protected void onResume() {
        super.onResume();
        resumed = true;
        SyncService.observe(observer, true);
        showQueue();
        if (permissionStart) {
            permissionStart = false;
            startRecording();
        }
    }

    @Override protected void onPause() {
        resumed = false;
        SyncService.observe(observer, false);
        if (session != null && session.unsaved == null) {
            session.end = true;
            showSaving();
        }
        super.onPause();
    }

    @Override protected void onStop() {
        permissionStart = false;
        super.onStop();
    }

    private void startRecording() {
        if (!resumed || session != null) return;
        showQueue();
        if (mac == null) return;
        Session active = new Session(mac);
        session = active;
        record.setEnabled(false);
        save.setText("Остановить и сохранить");
        save.setVisibility(View.VISIBLE);
        cancel.setVisibility(View.VISIBLE);
        cancel.setEnabled(true);
        save.setEnabled(true);
        message.setText("Включается микрофон…");
        getWindow().addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);
        new Thread(() -> capture(active), "voice-record").start();
    }

    private void timer(Session active) {
        if (session != active || active.end || !resumed || isDestroyed()) return;
        long seconds = (SystemClock.elapsedRealtime() - active.started) / 1000;
        message.setText("Идёт запись · " + seconds + " с из 120");
        main.postDelayed(() -> timer(active), 1000);
    }

    private void capture(Session active) {
        AudioRecord mic = null;
        ByteArrayOutputStream pcm = new ByteArrayOutputStream();
        boolean failed = false;
        try {
            int rate = VoiceQueue.RATE;
            int channel = AudioFormat.CHANNEL_IN_MONO, format = AudioFormat.ENCODING_PCM_16BIT;
            int min = AudioRecord.getMinBufferSize(rate, channel, format);
            if (min <= 0) throw new IOException();
            mic = new AudioRecord(MediaRecorder.AudioSource.MIC, rate, channel, format, Math.max(min, 8192));
            if (mic.getState() != AudioRecord.STATE_INITIALIZED) throw new IOException();
            if (!active.end) {
                mic.startRecording();
                if (mic.getRecordingState() != AudioRecord.RECORDSTATE_RECORDING) throw new IOException();
                main.post(() -> timer(active));
            }
            byte[] chunk = new byte[4096];
            while (!active.end && pcm.size() < VoiceQueue.MAX_PCM
                    && SystemClock.elapsedRealtime() - active.started < 120000) {
                int n = mic.read(chunk, 0, Math.min(chunk.length, VoiceQueue.MAX_PCM - pcm.size()),
                        AudioRecord.READ_NON_BLOCKING);
                if (n < 0) throw new IOException();
                if (n > 0) pcm.write(chunk, 0, n);
                else SystemClock.sleep(15);
            }
        } catch (Exception interrupted) {
            failed = true;
        } finally {
            active.end = true;
            if (mic != null) {
                try {
                    if (mic.getRecordingState() == AudioRecord.RECORDSTATE_RECORDING) mic.stop();
                } catch (RuntimeException ignored) {
                    // Even when Android revokes the input, release and retain any captured samples.
                } finally {
                    mic.release();
                }
            }
        }
        final boolean inputFailed = failed;
        main.post(() -> {
            // Serialize cancellation and the decision to save on the same thread as the buttons.
            if (active.discard || pcm.size() < VoiceQueue.MIN_PCM) {
                reset(active.discard ? "Запись отменена." : inputFailed
                        ? "Микрофон недоступен. Проверьте разрешение и повторите запись."
                        : "Запись слишком короткая. Начните ещё раз.");
                return;
            }
            showSaving();
            new Thread(() -> persist(active, pcm.toByteArray()), "voice-save").start();
        });
    }

    private void persist(Session active, byte[] pcm) {
        try {
            VoiceQueue.save(this, active.owner, active.id, active.date, pcm);
        } catch (Exception unavailable) {
            main.post(() -> {
                if (isDestroyed() || session != active) return;
                active.unsaved = pcm;
                message.setText("Не удалось сохранить запись на телефоне. Освободите место и повторите.");
                getWindow().clearFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);
                save.setText("Повторить сохранение");
                save.setEnabled(true);
                cancel.setEnabled(true);
            });
            return;
        }
        SyncService.request(getApplicationContext());
        SyncService.changed();
        main.post(() -> reset("Запись сохранена. Получатель — " + active.owner.host + "."));
    }

    private void showSaving() {
        if (isDestroyed()) return;
        message.setText("Сохранение записи…");
        save.setEnabled(false);
        cancel.setEnabled(false);
        getWindow().clearFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);
    }

    private void reset(String text) {
        if (isDestroyed()) return;
        session = null;
        message.setText(text);
        save.setVisibility(View.GONE);
        cancel.setVisibility(View.GONE);
        getWindow().clearFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);
        showQueue();
    }

    private void line(String text) {
        TextView item = new TextView(this);
        item.setText(text);
        records.addView(item);
    }

    private String time(long millis) {
        return DateFormat.getDateTimeInstance(DateFormat.SHORT, DateFormat.SHORT).format(new Date(millis));
    }

    private void showQueue() {
        if (isDestroyed()) return;
        records.removeAllViews();
        try {
            mac = new DeviceStore(this).load();
            line(mac == null ? "Подключите телефон к Mac через «Спутник»." : "Mac для записи — " + mac.host);
            File[] entries = VoiceQueue.entries(this);
            for (int i = entries.length - 1; i >= 0; i--) {
                File entry = entries[i];
                String pin = VoiceQueue.owner(entry);
                boolean current = mac != null && mac.pin.equals(pin);
                String status = VoiceQueue.blocked(entry) ? "Mac не принял запись"
                        : current ? "Ожидает доставки" : "Ожидает прежний Mac";
                line(time(VoiceQueue.captured(entry)) + " · " + status + " · "
                        + (current ? mac.host : "Mac " + pin.substring(0, 8)));
            }
            long last = mac == null ? 0 : getSharedPreferences("voice-receipts", MODE_PRIVATE).getLong(mac.pin, 0);
            if (last != 0) line("Последняя доставка на Mac — " + time(last) + ". Откройте «Входящие».");
        } catch (Exception unavailable) {
            mac = null;
            line("Не удалось открыть защищённое хранилище телефона.");
        }
        record.setEnabled(mac != null && session == null);
    }
}
