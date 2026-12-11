package app.sputnik.companion;

import android.content.Context;
import android.system.Os;
import android.system.OsConstants;
import java.io.ByteArrayOutputStream;
import java.io.DataInputStream;
import java.io.File;
import java.io.FileDescriptor;
import java.io.FileInputStream;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.nio.ByteBuffer;
import java.nio.ByteOrder;
import java.nio.charset.StandardCharsets;
import java.time.OffsetDateTime;
import java.util.Arrays;
import java.util.Comparator;
import java.util.UUID;
import javax.net.ssl.HttpsURLConnection;
import org.json.JSONObject;

/** One encrypted, atomic receipt per voice memo, scoped to the paired Mac certificate. */
final class VoiceQueue {
    static final int RATE = 16000, MAX_PCM = RATE * 2 * 120, MIN_PCM = RATE / 2;
    private static final String NAME = "[a-f0-9]{64}\\.[0-9]{1,16}\\.[a-f0-9-]{36}\\.(voice|blocked)";
    private static File directory(Context context) throws IOException {
        File folder = new File(context.getNoBackupFilesDir(), "voice");
        if (!folder.isDirectory() && !folder.mkdir() && !folder.isDirectory()) throw new IOException();
        return folder;
    }

    static File[] entries(Context context) throws IOException {
        File[] files = directory(context).listFiles((dir, name) -> name.matches(NAME));
        if (files == null) throw new IOException();
        Arrays.sort(files, Comparator.comparingLong(VoiceQueue::captured));
        return files;
    }

    static long captured(File file) {
        return Long.parseLong(file.getName().split("\\.")[1]);
    }

    static String owner(File file) {
        return file.getName().substring(0, 64);
    }

    static boolean blocked(File file) {
        return file.getName().endsWith(".blocked");
    }

    private static byte[] aad(String pin, String id) {
        return ("sputnik-voice-1/" + pin + "/" + id).getBytes(StandardCharsets.US_ASCII);
    }

    static void save(Context context, MacClient mac, UUID id, OffsetDateTime date, byte[] pcm) throws Exception {
        if (pcm.length < MIN_PCM || pcm.length > MAX_PCM || pcm.length % 2 != 0) throw new IOException();
        File directory = directory(context);
        byte[] stamp = date.toString().getBytes(StandardCharsets.US_ASCII);
        ByteBuffer bytes = ByteBuffer.allocate(1 + stamp.length + 44 + pcm.length).order(ByteOrder.LITTLE_ENDIAN);
        bytes.put((byte)stamp.length).put(stamp);
        bytes.putInt(0x46464952).putInt(36 + pcm.length).putInt(0x45564157); // RIFF, WAVE
        bytes.putInt(0x20746d66).putInt(16).putShort((short)1).putShort((short)1); // fmt, PCM, mono
        bytes.putInt(RATE).putInt(RATE * 2).putShort((short)2).putShort((short)16);
        bytes.putInt(0x61746164).putInt(pcm.length).put(pcm);
        byte[] encrypted = DeviceStore.encrypt(bytes.array(), aad(mac.pin, id.toString()));
        File temp = File.createTempFile("saving-", ".tmp", directory);
        File dest = new File(directory, mac.pin + "." + date.toInstant().toEpochMilli() + "." + id + ".voice");
        try {
            try (FileOutputStream out = new FileOutputStream(temp)) {
                out.write(encrypted);
                out.getFD().sync();
            }
            Os.rename(temp.getPath(), dest.getPath());
            FileDescriptor dirFd = Os.open(directory.getPath(), OsConstants.O_RDONLY, 0);
            try {
                Os.fsync(dirFd);
            } finally {
                Os.close(dirFd);
            }
        } finally {
            temp.delete();
        }
    }

    static boolean deliver(Context context, MacClient mac) throws Exception {
        int sent = 0;
        for (File f : entries(context)) {
            if (!mac.pin.equals(owner(f)) || blocked(f)) continue;
            if (!SyncService.stillPaired(context, mac)) return true;
            if (sent >= 4) return false;
            String id = f.getName().split("\\.")[2];
            byte[] envelope;
            try {
                long len = f.length();
                if (!f.exists()) continue;
                if (len < 28 || len > MAX_PCM + 200) {
                    markBlocked(f);
                    continue;
                }
                byte[] sealed = new byte[(int)len];
                try (DataInputStream in = new DataInputStream(new FileInputStream(f))) {
                    in.readFully(sealed);
                }
                envelope = DeviceStore.decrypt(sealed, aad(mac.pin, id));
            } catch (javax.crypto.AEADBadTagException corrupted) {
                markBlocked(f);
                continue;
            }
            if (envelope.length == 0) {
                markBlocked(f);
                continue;
            }
            int stampLength = envelope[0] & 0xff;
            int start = 1 + stampLength;
            if (start + 44 + MIN_PCM > envelope.length) {
                markBlocked(f);
                continue;
            }
            String stamp = new String(envelope, 1, stampLength, StandardCharsets.US_ASCII);
            try {
                send(mac, id, stamp, envelope, start);
            } catch (MacClient.ApiError error) {
                if (error.status != 400 && error.status != 409 && error.status != 413) throw error;
                markBlocked(f);
                continue;
            }
            if (!f.delete() && f.exists()) return false;
            context.getSharedPreferences("voice-receipts", Context.MODE_PRIVATE).edit()
                    .putLong(mac.pin, System.currentTimeMillis()).apply();
            SyncService.changed();
            sent++;
        }
        return true;
    }

    private static void markBlocked(File f) throws IOException {
        File dest = new File(f.getParentFile(), f.getName().replace(".voice", ".blocked"));
        if (!f.renameTo(dest) && f.exists()) throw new IOException();
        SyncService.changed();
    }

    private static void send(MacClient mac, String id, String stamp, byte[] data, int start) throws Exception {
        HttpsURLConnection conn = mac.open("POST", "/v1/voice");
        try {
            conn.setDoOutput(true);
            conn.setReadTimeout(60000);
            conn.setFixedLengthStreamingMode(data.length - start);
            conn.setRequestProperty("Content-Type", "audio/wav");
            conn.setRequestProperty("X-Sputnik-Id", id);
            conn.setRequestProperty("X-Sputnik-Captured-At", stamp);
            try (OutputStream out = conn.getOutputStream()) {
                out.write(data, start, data.length - start);
            }
            int status = conn.getResponseCode();
            if (status != 200 && status != 201) throw new MacClient.ApiError(status);
            try (InputStream in = conn.getInputStream()) {
                ByteArrayOutputStream ack = new ByteArrayOutputStream();
                byte[] buffer = new byte[1024];
                int n;
                while ((n = in.read(buffer)) != -1) {
                    if (ack.size() + n > 4096) throw new IOException();
                    ack.write(buffer, 0, n);
                }
                JSONObject result = new JSONObject(ack.toString("UTF-8"));
                if (!result.optBoolean("ok") || !id.equals(result.optString("id"))) throw new IOException();
            }
        } finally {
            conn.disconnect();
        }
    }
}
