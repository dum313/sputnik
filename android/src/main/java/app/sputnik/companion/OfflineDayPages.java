package app.sputnik.companion;

import android.app.Activity;
import android.app.AlertDialog;
import android.content.Context;
import android.graphics.Bitmap;
import android.graphics.BitmapFactory;
import android.text.InputType;
import android.util.AtomicFile;
import android.widget.*;
import java.io.ByteArrayOutputStream;
import java.io.File;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.nio.charset.StandardCharsets;
import java.util.UUID;
import javax.net.ssl.HttpsURLConnection;
import org.json.JSONArray;
import org.json.JSONObject;

/** Explicitly selected page previews survive offline. Only encrypted JPEGs are persisted. */
final class OfflineDayPages {
    private static final int MAX_PAGE = 5 * 1024 * 1024, MAX_TOTAL = 20 * 1024 * 1024;
    private static File folder(Context c) { return new File(c.getNoBackupFilesDir(), "offline-day-pages"); }
    static void erase(Context c) {
        File[] files = folder(c).listFiles();
        if (files != null) for (File file : files) file.delete();
    }
    private static byte[] aad(MacClient mac, String key) throws Exception {
        return ("offline-day-page/v1/" + NextWidget.binding(mac) + "/" + key).getBytes(StandardCharsets.UTF_8);
    }
    private static boolean active(Activity a, MacClient mac) {
        try { return !a.isFinishing() && !a.isDestroyed() && SyncService.stillPaired(a, mac); }
        catch (Exception unavailable) { return false; }
    }
    private static void message(Activity a, String text) {
        Toast.makeText(a, text, Toast.LENGTH_LONG).show();
    }
    static void choose(Activity a, MacClient mac, Runnable update) {
        message(a, "Получаю список с Mac…");
        new Thread(() -> {
            try {
                JSONArray rows = mac.request("POST", "/v1/offline-day", new JSONObject().put("action", "attachments")).getJSONArray("items");
                String[] names = new String[rows.length()];
                for (int i = 0; i < names.length; i++) names[i] = rows.getJSONObject(i).getString("name");
                a.runOnUiThread(() -> {
                    if (!active(a, mac)) return;
                    if (names.length == 0) { message(a, "Во входящих пока нет фото или PDF."); return; }
                    new AlertDialog.Builder(a).setTitle("Недавние фото и PDF").setItems(names, (dialog,i) ->
                            pick(a, mac, rows.optJSONObject(i), update)).setNegativeButton("Отмена", null).show();
                });
            } catch (Exception failure) {
                a.runOnUiThread(() -> { if (active(a,mac)) message(a, "Не удалось получить вложения. Проверьте связь с Mac."); });
            }
        }, "offline-day-pages").start();
    }
    private static void pick(Activity a, MacClient mac, JSONObject doc, Runnable update) {
        int total = Math.max(1, doc.optInt("page_count"));
        boolean pdf = "application/pdf".equals(doc.optString("mime"));
        AlertDialog.Builder choice = new AlertDialog.Builder(a).setTitle(doc.optString("name")).setNegativeButton("Отмена", null);
        if (total == 1) {
            String prompt = pdf && doc.optInt("page_count") == 0 ? "Пока доступна первая страница PDF. Сохранить её?"
                    : pdf ? "Сохранить страницу PDF на телефон?" : "Сохранить изображение для просмотра без Mac?";
            choice.setMessage(prompt).setPositiveButton("Сохранить", (d,w) -> download(a,mac,doc,1,update)).show();
            return;
        }
        EditText page = new EditText(a);
        page.setSingleLine(true);
        page.setInputType(InputType.TYPE_CLASS_NUMBER);
        page.setText("1"); page.selectAll();
        AlertDialog dialog = choice.setMessage("Номер страницы от 1 до " + total).setView(page)
                .setPositiveButton("Сохранить", null).create();
        dialog.setOnShowListener(d -> dialog.getButton(AlertDialog.BUTTON_POSITIVE).setOnClickListener(v -> {
            try {
                int n = Integer.parseInt(page.getText().toString());
                if (n < 1 || n > total) throw new NumberFormatException();
                dialog.dismiss(); download(a, mac, doc, n, update);
            } catch (NumberFormatException invalid) { page.setError("Введите число от 1 до " + total); }
        }));
        dialog.show();
    }

    private static void download(Activity a, MacClient mac, JSONObject doc, int page, Runnable update) {
        message(a, "Сохраняю страницу с Mac…");
        new Thread(() -> {
            try {
                String id = UUID.fromString(doc.getString("id")).toString();
                String key = id + "-" + page;
                String title = doc.getString("name") + ("application/pdf".equals(doc.optString("mime")) ? " · стр. " + page : "");
                byte[] jpeg = preview(mac, id, page);
                synchronized (OfflineDayStore.class) {
                    JSONObject pages = OfflineDayStore.cached(a, mac, "pages");
                    File dir = folder(a);
                    if (!dir.isDirectory() && !dir.mkdir()) throw new IOException();
                    File[] files = dir.listFiles();
                    if (files == null) throw new IOException();
                    long bytes = jpeg.length + 28;
                    for (File file : files) if (!file.getName().equals(key)) bytes += file.length();
                    if (bytes > MAX_TOTAL) throw new StorageFull();
                    AtomicFile file = new AtomicFile(new File(dir,key));
                    byte[] sealed = DeviceStore.encrypt(jpeg, aad(mac,key));
                    FileOutputStream out = file.startWrite();
                    try { out.write(sealed); file.finishWrite(out); }
                    catch (IOException e) { file.failWrite(out); throw e; }
                    OfflineDayStore.put(a, mac, "pages", pages.put(key,title));
                }
                a.runOnUiThread(() -> { if (active(a,mac)) { update.run(); message(a,"Страница сохранена на телефоне."); } });
            } catch (Exception failure) {
                a.runOnUiThread(() -> { if (active(a,mac)) message(a, failure instanceof StorageFull ?
                        "На страницы выделено 20 МБ. Уберите ненужную страницу и повторите." :
                        "Не удалось сохранить страницу. Проверьте связь с Mac и откройте вложение заново."); });
            }
        },"offline-day-save-page").start();
    }
    private static final class StorageFull extends IOException {}
    private static byte[] preview(MacClient mac, String id, int page) throws Exception {
        HttpsURLConnection conn = mac.open("GET", "/v1/cabinet/api/inbox/" + id + "/attachment/page/" + page);
        try {
            conn.setReadTimeout(60000);
            int status = conn.getResponseCode();
            if (status != 200 || !"image/jpeg".equalsIgnoreCase(conn.getContentType())) throw new IOException();
            long size = conn.getContentLengthLong();
            if (size > MAX_PAGE) throw new IOException();
            try (InputStream in = conn.getInputStream(); ByteArrayOutputStream out = new ByteArrayOutputStream()) {
                byte[] block = new byte[8192]; int n;
                while ((n = in.read(block)) != -1) {
                    if (out.size() + n > MAX_PAGE) throw new IOException();
                    out.write(block,0,n);
                }
                if (size >= 0 && size != out.size()) throw new IOException();
                byte[] jpeg = out.toByteArray();
                BitmapFactory.Options info = new BitmapFactory.Options(); info.inJustDecodeBounds = true;
                BitmapFactory.decodeByteArray(jpeg,0,jpeg.length,info);
                if (info.outWidth < 1 || info.outHeight < 1 || info.outWidth > 2400 || info.outHeight > 2400)
                    throw new IOException();
                return jpeg;
            }
        } finally { conn.disconnect(); }
    }

    static void open(Activity a, MacClient mac, String key, String title, Runnable update) {
        new Thread(() -> {
            try {
                byte[] jpeg;
                synchronized (OfflineDayStore.class) {
                    if (!key.matches("[a-f0-9-]{36}-[1-9][0-9]{0,9}") ||
                            !OfflineDayStore.cached(a, mac, "pages").has(key)) throw new IOException();
                    File file = new File(folder(a),key);
                    if (file.length() > MAX_PAGE + 28 || !file.isFile()) throw new IOException();
                    jpeg = DeviceStore.decrypt(new AtomicFile(file).readFully(), aad(mac,key));
                }
                Bitmap image = BitmapFactory.decodeByteArray(jpeg,0,jpeg.length);
                if (image == null) throw new IOException();
                a.runOnUiThread(() -> { if (active(a, mac)) show(a,mac,key,title,image,update); });
            } catch (Exception failure) { a.runOnUiThread(() -> { if (active(a,mac)) message(a,"Не удалось открыть сохранённую страницу."); }); }
        }, "offline-day-open-page").start();
    }
    private static void show(Activity a, MacClient mac, String key, String title, Bitmap bitmap, Runnable update) {
        LinearLayout box = new LinearLayout(a); box.setOrientation(LinearLayout.VERTICAL);
        Button zoom = new Button(a); zoom.setAllCaps(false); zoom.setText("Увеличить"); box.addView(zoom);
        ScrollView vertical = new ScrollView(a); HorizontalScrollView horizontal = new HorizontalScrollView(a);
        ImageView page = new ImageView(a); page.setContentDescription("Изображение · " + title);
        page.setImageBitmap(bitmap); page.setScaleType(ImageView.ScaleType.FIT_CENTER);
        horizontal.addView(page); vertical.addView(horizontal); box.addView(vertical);
        boolean[] enlarged = {false};
        Runnable resize = () -> {
            int width = Math.max(1, horizontal.getWidth()) * (enlarged[0] ? 2 : 1);
            page.setLayoutParams(new android.widget.FrameLayout.LayoutParams(width,
                    Math.max(1,(int)((long)width * bitmap.getHeight() / bitmap.getWidth()))));
            zoom.setText(enlarged[0] ? "Уместить страницу" : "Увеличить");
        };
        zoom.setOnClickListener(v -> { enlarged[0] = !enlarged[0]; resize.run(); });
        new AlertDialog.Builder(a).setTitle(title).setView(box).setPositiveButton("Закрыть",null)
                .setNeutralButton("Убрать с телефона",(d,w) -> {
                    try {
                        synchronized (OfflineDayStore.class) {
                            JSONObject pages = OfflineDayStore.cached(a,mac,"pages"); pages.remove(key);
                            OfflineDayStore.put(a, mac, "pages", pages);
                            new AtomicFile(new File(folder(a),key)).delete();
                        }
                        update.run();
                    } catch (Exception failure) { message(a,"Не удалось убрать страницу."); }
                }).show();
        horizontal.post(resize);
    }
}
