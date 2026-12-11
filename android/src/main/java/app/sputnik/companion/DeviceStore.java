package app.sputnik.companion;

import android.content.Context;
import android.content.SharedPreferences;
import android.security.keystore.KeyGenParameterSpec;
import android.security.keystore.KeyProperties;
import android.util.Base64;
import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.security.KeyStore;
import javax.crypto.Cipher;
import javax.crypto.KeyGenerator;
import javax.crypto.SecretKey;
import javax.crypto.spec.GCMParameterSpec;
import org.json.JSONObject;

final class DeviceStore {
    private static final String ALIAS = "sputnik-paired-device";
    private final SharedPreferences preferences;
    DeviceStore(Context context) {
        preferences = context.getSharedPreferences("sputnik-pairing", Context.MODE_PRIVATE);
    }
    private SecretKey key() throws Exception {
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
    void save(MacClient mac) throws Exception {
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
    void clear() {
        preferences.edit().clear().apply();
    }
}
