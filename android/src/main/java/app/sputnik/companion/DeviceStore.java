package app.sputnik.companion;

import android.content.Context;
import android.content.SharedPreferences;
import android.security.keystore.KeyGenParameterSpec;
import android.security.keystore.KeyProperties;
import android.util.Base64;
import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.security.KeyStore;
import java.util.Arrays;
import javax.crypto.Cipher;
import javax.crypto.KeyGenerator;
import javax.crypto.SecretKey;
import javax.crypto.spec.GCMParameterSpec;
import org.json.JSONObject;

final class DeviceStore {
    private static final String ALIAS = "sputnik-paired-device";
    private final Context context;
    private final SharedPreferences preferences;
    private static final Object PAIR_LOCK = new Object();
    DeviceStore(Context context) {
        this.context = context.getApplicationContext();
        preferences = context.getSharedPreferences("sputnik-pairing", Context.MODE_PRIVATE);
    }
    private static synchronized SecretKey key() throws Exception {
        KeyStore keys = KeyStore.getInstance("AndroidKeyStore");
        keys.load(null);
        SecretKey existing = (SecretKey) keys.getKey(ALIAS, null);
        if (existing != null)
            return existing;
        KeyGenerator generator = KeyGenerator.getInstance(KeyProperties.KEY_ALGORITHM_AES, "AndroidKeyStore");
        generator.init(new KeyGenParameterSpec
                               .Builder(ALIAS, KeyProperties.PURPOSE_ENCRYPT | KeyProperties.PURPOSE_DECRYPT)
                               .setBlockModes(KeyProperties.BLOCK_MODE_GCM)
                               .setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_NONE)
                               .build());
        return generator.generateKey();
    }
    static byte[] encrypt(byte[] plain, byte[] aad) throws Exception {
        Cipher cipher = Cipher.getInstance("AES/GCM/NoPadding");
        cipher.init(Cipher.ENCRYPT_MODE, key());
        cipher.updateAAD(aad);
        byte[] ciphertext = cipher.doFinal(plain);
        byte[] iv = cipher.getIV();
        if (iv.length != 12)
            throw new IOException();
        byte[] result = Arrays.copyOf(iv, iv.length + ciphertext.length);
        System.arraycopy(ciphertext, 0, result, iv.length, ciphertext.length);
        return result;
    }

    static byte[] decrypt(byte[] sealed, byte[] aad) throws Exception {
        if (sealed.length < 28)
            throw new IOException();
        Cipher cipher = Cipher.getInstance("AES/GCM/NoPadding");
        cipher.init(Cipher.DECRYPT_MODE, key(), new GCMParameterSpec(128, sealed, 0, 12));
        cipher.updateAAD(aad);
        return cipher.doFinal(sealed, 12, sealed.length - 12);
    }

    void save(MacClient mac) throws Exception {
        synchronized (PAIR_LOCK) {
            saveLocked(mac);
            NextWidget.refreshLocal(context);
        }
    }

    private void saveLocked(MacClient mac) throws Exception {
        JSONObject record = new JSONObject()
                                    .put("host", mac.host)
                                    .put("port", mac.port)
                                    .put("pin", mac.pin)
                                    .put("token", mac.token);
        Cipher cipher = Cipher.getInstance("AES/GCM/NoPadding");
        cipher.init(Cipher.ENCRYPT_MODE, key());
        byte[] payload = cipher.doFinal(record.toString().getBytes(StandardCharsets.UTF_8));
        if (!preferences.edit()
                        .putString("iv", Base64.encodeToString(cipher.getIV(), Base64.NO_WRAP))
                        .putString("payload", Base64.encodeToString(payload, Base64.NO_WRAP))
                        .commit())
            throw new IOException();
    }
    MacClient load() throws Exception {
        String payload = preferences.getString("payload", null);
        if (payload == null)
            return null;
        Cipher cipher = Cipher.getInstance("AES/GCM/NoPadding");
        byte[] iv = Base64.decode(preferences.getString("iv", ""), Base64.NO_WRAP);
        cipher.init(Cipher.DECRYPT_MODE, key(), new GCMParameterSpec(128, iv));
        JSONObject item = new JSONObject(
                new String(cipher.doFinal(Base64.decode(payload, Base64.NO_WRAP)), StandardCharsets.UTF_8));
        return new MacClient(
                item.getString("host"), item.getInt("port"), item.getString("pin"), item.getString("token"));
    }
    boolean hasPairing() {
        return preferences.contains("payload");
    }

    void clearIfCurrent(MacClient expected) throws Exception {
        synchronized (PAIR_LOCK) {
            MacClient current = load();
            if (current != null && expected.token.equals(current.token) && expected.pin.equals(current.pin))
                clear();
        }
    }

    void clear() {
        synchronized (PAIR_LOCK) {
            preferences.edit().clear().commit();
            NextWidget.clear(context);
            OfflineDayStore.onUnpair(context);
            Reminders.onUnpair(context);
            SyncService.cancel(context);
        }
    }
}
