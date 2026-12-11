package app.sputnik.companion;

import android.content.Context;
import android.net.Uri;
import android.system.Os;
import android.system.OsConstants;
import android.util.Base64;
import java.io.*;
import java.nio.charset.StandardCharsets;
import java.time.OffsetDateTime;
import java.util.Arrays;
import javax.net.ssl.HttpsURLConnection;
import org.json.JSONObject;

/** Files remain inside the app until this Mac acknowledges durable receipt of the same ID. */
final class AttachmentQueue {
    private static final int CHUNK = 256 * 1024, MAX = 20 * 1024 * 1024;
    private static File directory(Context c) throws IOException {
        File d = new File(c.getNoBackupFilesDir(), "attachments");
        if (!d.isDirectory() && !d.mkdir() && !d.isDirectory()) throw new IOException();
        return d;
    }

    private static byte[] aad(String key, int index) {
        return ("sputnik-attachment/" + key + "/" + index).getBytes(StandardCharsets.US_ASCII);
    }

    private static void frame(DataOutputStream out, byte[] bytes, String key, int index) throws Exception {
        byte[] sealed = DeviceStore.encrypt(bytes, aad(key, index));
        out.writeInt(sealed.length);
        out.write(sealed);
    }

    private static byte[] read(DataInputStream in, String key, int index, int limit) throws Exception {
        int size = in.readInt();
        if (size < 28 || size > limit + 28) throw new IOException();
        byte[] sealed = new byte[size];
        in.readFully(sealed);
        return DeviceStore.decrypt(sealed, aad(key, index));
    }

    static void save(Context c, MacClient mac, Uri uri, String mime, String name, String id) throws Exception {
        if (!SyncService.stillPaired(c, mac)) throw new IOException("Привязка изменилась. Откройте вложение снова.");
        File d = directory(c), dest = new File(d, mac.pin + "." + id + ".pending");
        if (dest.isFile()) return;
        String key = mac.pin + "/" + id;
        File tmp = File.createTempFile("saving-", ".tmp", d);
        try {
            try (InputStream raw = c.getContentResolver().openInputStream(uri);
                    FileOutputStream file = new FileOutputStream(tmp);
                    DataOutputStream out = new DataOutputStream(new BufferedOutputStream(file))) {
                if (raw == null) throw new IOException("Не удалось открыть вложение.");
                JSONObject info = new JSONObject().put("name", name).put("mime", mime).put("stamp", OffsetDateTime.now().toString());
                frame(out, info.toString().getBytes(StandardCharsets.UTF_8), key, 0);
                byte[] buffer = new byte[CHUNK];
                int index = 1, length = 0;
                BufferedInputStream input = new BufferedInputStream(raw);
                for (;;) {
                    int used = 0, n;
                    while (used < buffer.length && (n = input.read(buffer, used, buffer.length - used)) > 0) used += n;
                    if (used == 0) break;
                    length += used;
                    if (length > MAX) throw new IOException("Файл превышает 20 МБ.");
                    if (index == 1 && !matches(mime, buffer, used)) throw new IOException("Нужен файл PNG, JPEG или PDF.");
                    frame(out, used == CHUNK ? buffer : Arrays.copyOf(buffer, used), key, index++);
                }
                if (length == 0) throw new IOException("Файл пуст.");
                // Authenticated footer binds both the final length and the number of encrypted frames.
                frame(out, Integer.toString(length).getBytes(StandardCharsets.US_ASCII), key, -1);
                out.writeInt(index - 1);
                out.writeInt(length);
                out.flush();
                file.getFD().sync();
            }
            Os.rename(tmp.getPath(), dest.getPath());
            FileDescriptor dirFd = Os.open(d.getPath(), OsConstants.O_RDONLY, 0);
            try { Os.fsync(dirFd); } finally { Os.close(dirFd); }
        } finally { tmp.delete(); }
    }

    private static boolean matches(String mime, byte[] data, int length) {
        byte[] signature;
        switch (mime) {
            case "image/png": signature = new byte[]{(byte)137,80,78,71,13,10,26,10}; break;
            case "image/jpeg": signature = new byte[]{(byte)255,(byte)216,(byte)255}; break;
            case "application/pdf": signature = "%PDF-".getBytes(StandardCharsets.US_ASCII); break;
            default: return false;
        }
        if (length < signature.length) return false;
        for (int i=0; i<signature.length; i++) if (data[i] != signature[i]) return false;
        return true;
    }

    static String status(Context c, MacClient mac) {
        File[] files = new File(c.getNoBackupFilesDir(), "attachments").listFiles();
        int waiting = 0, blocked = 0, old = 0;
        if (files != null) for (File f : files) {
            String n = f.getName();
            if (!n.endsWith(".pending") && !n.endsWith(".blocked")) continue;
            if (mac == null || !n.startsWith(mac.pin + ".")) old++;
            else if (n.endsWith(".blocked")) blocked++;
            else waiting++;
        }
        String s = waiting > 0 ? "Вложения ожидают доставки: " + waiting + ". " : "";
        if (old > 0) s += "Для прежнего Mac: " + old + ". ";
        if (blocked > 0) s += "Mac отклонил вложений: " + blocked + ". Повторите отправку через «Поделиться».";
        return s.trim();
    }

    static boolean deliver(Context c, MacClient mac) throws Exception {
        File[] files = directory(c).listFiles((dir, n) -> n.startsWith(mac.pin + ".") && n.endsWith(".pending"));
        if (files == null) throw new IOException();
        Arrays.sort(files);
        for (int i=0; i<Math.min(files.length, 3); i++) {
            if (!SyncService.stillPaired(c, mac)) return true;
            File f = files[i];
            String id = f.getName().split("\\.")[1];
            try {
                send(f, mac, id);
            } catch (MacClient.ApiError response) {
                if (response.status == 404) return false; // Mac still on an earlier release.
                if (response.status != 400 && response.status != 409 && response.status != 413) throw response;
                Os.rename(f.getPath(), f.getPath().replace(".pending", ".blocked"));
                continue;
            } catch (javax.crypto.AEADBadTagException | EOFException corrupted) {
                Os.rename(f.getPath(), f.getPath().replace(".pending", ".blocked"));
                continue;
            }
            if (!f.delete() && f.exists()) return false;
        }
        return files.length <= 3;
    }

    private static void send(File f, MacClient mac, String id) throws Exception {
        String key = mac.pin + "/" + id;
        int count, length;
        try (RandomAccessFile trailer = new RandomAccessFile(f, "r")) {
            if (trailer.length() < 8) throw new EOFException();
            trailer.seek(trailer.length() - 8);
            count = trailer.readInt();
            length = trailer.readInt();
        }
        if (length <= 0 || length > MAX || count != (length + CHUNK - 1) / CHUNK) throw new EOFException();
        HttpsURLConnection conn = mac.open("POST", "/v1/attachment");
        try (DataInputStream in = new DataInputStream(new BufferedInputStream(new FileInputStream(f)))) {
            JSONObject info = new JSONObject(new String(read(in,key,0,4096), StandardCharsets.UTF_8));
            conn.setDoOutput(true);
            conn.setFixedLengthStreamingMode(length);
            conn.setReadTimeout(90000);
            conn.setRequestProperty("Content-Type", info.getString("mime"));
            conn.setRequestProperty("X-Sputnik-Id", id);
            conn.setRequestProperty("X-Sputnik-Captured-At", info.getString("stamp"));
            conn.setRequestProperty("X-Sputnik-Filename", Base64.encodeToString(info.getString("name").getBytes(StandardCharsets.UTF_8),
                    Base64.URL_SAFE | Base64.NO_PADDING | Base64.NO_WRAP));
            try (OutputStream output = conn.getOutputStream()) {
                int total = 0;
                for (int i=1; i<=count; i++) {
                    byte[] plaintext = read(in,key,i,CHUNK);
                    total += plaintext.length;
                    if (i == count) {
                        String footer = new String(read(in,key,-1,16), StandardCharsets.US_ASCII);
                        if (!Integer.toString(length).equals(footer) || length != total) throw new EOFException();
                    }
                    output.write(plaintext);
                }
            }
            int code = conn.getResponseCode();
            if (code != 200) throw new MacClient.ApiError(code);
            try (InputStream input = conn.getInputStream(); ByteArrayOutputStream ack = new ByteArrayOutputStream()) {
                byte[] buf = new byte[1024]; int n;
                while ((n=input.read(buf)) != -1) {
                    if (ack.size() + n > 4096) throw new IOException();
                    ack.write(buf,0,n);
                }
                JSONObject receipt = new JSONObject(ack.toString("UTF-8"));
                if (!receipt.optBoolean("ok") || !id.equals(receipt.optString("id"))) throw new IOException();
            }
        } finally { conn.disconnect(); }
    }
}
