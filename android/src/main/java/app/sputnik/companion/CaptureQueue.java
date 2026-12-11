package app.sputnik.companion;

import android.content.ContentValues;
import android.content.Context;
import android.database.Cursor;
import android.database.sqlite.SQLiteDatabase;
import android.database.sqlite.SQLiteOpenHelper;
import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.time.OffsetDateTime;
import java.util.ArrayList;
import java.util.List;
import java.util.UUID;
import org.json.JSONObject;

/** Each row is the original, immutable request. Retries never reconstruct it from UI state. */
final class CaptureQueue extends SQLiteOpenHelper {
    static final int WAITING = 0, DELIVERED = 1, REJECTED = 2;
    private static CaptureQueue instance;

    private CaptureQueue(Context context) {
        super(context, "captures.db", null, 1);
    }

    static synchronized CaptureQueue get(Context context) {
        if (instance == null)
            instance = new CaptureQueue(context.getApplicationContext());
        return instance;
    }

    @Override public void onCreate(SQLiteDatabase db) {
        db.execSQL("CREATE TABLE captures (id TEXT PRIMARY KEY, owner TEXT NOT NULL, sealed BLOB NOT NULL,"
                + "created INTEGER NOT NULL, status INTEGER NOT NULL, error INTEGER NOT NULL DEFAULT 0)");
        db.execSQL("CREATE INDEX delivery ON captures(owner, status, created)");
    }
    @Override public void onUpgrade(SQLiteDatabase db, int from, int to) {
        throw new IllegalStateException("Unknown database version");
    }

    static final class Row {
        final String id, owner;
        final int status, error;
        final JSONObject body;
        Row(Cursor cursor) throws Exception {
            id = cursor.getString(0);
            owner = cursor.getString(1);
            status = cursor.getInt(2);
            error = cursor.getInt(3);
            body = new JSONObject(new String(DeviceStore.decrypt(cursor.getBlob(4), aad(id)), StandardCharsets.UTF_8));
        }
    }

    private static byte[] aad(String id) {
        return ("capture:" + id).getBytes(StandardCharsets.UTF_8);
    }

    static String saveCapture(Context context, MacClient mac, String kind, String text) throws Exception {
        return saveCapture(context, mac, kind, text, UUID.randomUUID().toString());
    }

    static String saveCapture(Context context, MacClient mac, String kind, String text, String requestId)
            throws Exception {
        text = text.trim();
        if ((!kind.equals("task") && !kind.equals("note") && !kind.equals("inbox")) || text.isEmpty()
                || text.codePointCount(0, text.length()) > 4000 || !UUID.fromString(requestId).toString().equals(requestId))
            throw new IllegalArgumentException("Введите задачу или заметку длиной до 4000 знаков.");
        get(context).insert(mac == null ? "" : mac.pin, kind, text, requestId);
        SyncService.request(context);
        return requestId;
    }

    private void insert(String owner, String kind, String text, String id) throws Exception {
        SQLiteDatabase db = getWritableDatabase();
        db.beginTransaction();
        try {
            try (Cursor c = db.rawQuery("SELECT id,owner,status,error,sealed FROM captures WHERE id=?",new String[]{id})) {
                if (c.moveToFirst()) {
                    Row existing = new Row(c);
                    if (!existing.owner.equals(owner) || !existing.body.getString("kind").equals(kind)
                            || !existing.body.getString("text").equals(text))
                        throw new IllegalArgumentException("Запись с таким идентификатором уже существует.");
                    db.setTransactionSuccessful();
                    return;
                }
            }
            OffsetDateTime now = OffsetDateTime.now();
            JSONObject body = new JSONObject().put("request_id", id).put("kind", kind).put("text", text)
                    .put("captured_at", now.toString());
            ContentValues row = new ContentValues();
            row.put("id", id);
            row.put("owner", owner);
            row.put("created", now.toInstant().toEpochMilli());
            row.put("status", WAITING);
            row.put("sealed", DeviceStore.encrypt(body.toString().getBytes(StandardCharsets.UTF_8), aad(id)));
            db.insertOrThrow("captures", null, row);
            db.setTransactionSuccessful();
        } finally {
            db.endTransaction();
        }
    }

    List<Row> recent() throws Exception {
        return rows("SELECT id,owner,status,error,sealed FROM captures ORDER BY (status=1), created DESC LIMIT 30",
                null);
    }

    private List<Row> rows(String query, String[] args) throws Exception {
        List<Row> list = new ArrayList<>();
        try (Cursor c = getReadableDatabase().rawQuery(query, args)) {
            while(c.moveToNext()) list.add(new Row(c));
        }
        return list;
    }

    int unassigned() {
        try (Cursor c = getReadableDatabase().rawQuery("SELECT count(*) FROM captures WHERE owner=''", null)) {
            c.moveToFirst();
            return c.getInt(0);
        }
    }

    void assignTo(MacClient mac) {
        ContentValues values = new ContentValues();
        values.put("owner", mac.pin);
        getWritableDatabase().update("captures", values, "owner=''", null);
    }

    void forgetRejected(String id) {
        getWritableDatabase().delete("captures", "id=? AND status=2", new String[]{id});
    }

    /** Returns false when a full batch has been processed and more work may remain. */
    boolean deliver(Context context, MacClient mac) throws Exception {
        List<Row> pending = rows("SELECT id,owner,status,error,sealed FROM captures WHERE owner=? AND status=0"
                + " ORDER BY (error=426),created,id LIMIT 20", new String[]{mac.pin});
        boolean waitingForUpdate = false;
        for (Row row : pending) {
            if (!SyncService.stillPaired(context, mac))
                break;
            ContentValues change = new ContentValues();
            try {
                if (waitingForUpdate && row.error == 426) continue;
                if (!mac.request("POST", "/v1/capture", row.body).optBoolean("ok"))
                    throw new IOException("Mac не подтвердил получение записи.");
                change.put("status", DELIVERED);
            } catch (MacClient.ApiError e) {
                if (e.status == 400 && "inbox".equals(row.body.optString("kind"))
                        && (waitingForUpdate || !mac.request("GET", "/v1/today", null).optBoolean("supports_inbox"))) {
                    waitingForUpdate = true;
                    change.put("error", 426);
                    getWritableDatabase().update("captures", change, "id=? AND status=0", new String[]{row.id});
                    continue;
                }
                if (e.status != 400 && e.status != 409 && e.status != 413 && e.status != 422)
                    throw e;
                change.put("status", REJECTED);
                change.put("error", e.status);
            }
            getWritableDatabase().update("captures", change, "id=? AND status=0", new String[]{row.id});
        }
        // A short receipt history is useful, private unsent drafts are never pruned.
        getWritableDatabase().execSQL("DELETE FROM captures WHERE status=1 AND id NOT IN"
                + " (SELECT id FROM captures WHERE status=1 ORDER BY created DESC LIMIT 30)");
        return !waitingForUpdate && pending.size() < 20;
    }
}
