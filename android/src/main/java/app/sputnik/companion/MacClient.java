package app.sputnik.companion;

import android.net.Uri;
import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.Proxy;
import java.net.URI;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.security.cert.CertificateException;
import java.security.cert.X509Certificate;
import java.util.Arrays;
import java.util.HashSet;
import java.util.Set;
import javax.net.ssl.HttpsURLConnection;
import javax.net.ssl.SSLContext;
import javax.net.ssl.TrustManager;
import javax.net.ssl.X509TrustManager;
import org.json.JSONObject;

final class MacClient {
    final String host;
    final int port;
    final String pin;
    final String token;

    MacClient(String host, int port, String pin, String token) {
        if (host == null || !host.matches("[A-Za-z0-9.:_-]{1,253}") || port < 1 || port > 65535 || pin == null
                || !pin.matches("[a-f0-9]{64}"))
            throw new IllegalArgumentException();
        this.host = host;
        this.port = port;
        this.pin = pin;
        this.token = token;
    }

    static final class Invitation {
        final MacClient mac;
        final String code;
        Invitation(Uri uri) {
            Set<String> keys = new HashSet<>(Arrays.asList("host", "port", "pin", "code"));
            if (uri == null || !uri.isHierarchical() || uri.toString().length() > 2048
                    || !"sputnik".equals(uri.getScheme()) || !"pair".equals(uri.getEncodedAuthority())
                    || !uri.getEncodedPath().isEmpty() || uri.getFragment() != null
                    || !uri.getQueryParameterNames().equals(keys))
                throw new IllegalArgumentException();
            for (String key : keys)
                if (uri.getQueryParameters(key).size() != 1)
                    throw new IllegalArgumentException();
            mac = new MacClient(uri.getQueryParameter("host"), Integer.parseInt(uri.getQueryParameter("port")),
                    uri.getQueryParameter("pin"), null);
            code = uri.getQueryParameter("code");
            if (code == null || !code.matches("[A-Za-z0-9_-]{6,256}"))
                throw new IllegalArgumentException();
        }
    }

    MacClient pair(String code) throws Exception {
        String device = request("POST", "/v1/pair", new JSONObject().put("code", code)).getString("token");
        if (!device.matches("[A-Za-z0-9._~-]{16,512}"))
            throw new IOException();
        return new MacClient(host, port, pin, device);
    }

    static final class ApiError extends IOException {
        final int status;
        ApiError(int status) {
            this.status = status;
        }
    }

    private byte[] fingerprint() {
        byte[] result = new byte[32];
        for (int i = 0; i < result.length; i++)
            result[i] = (byte) Integer.parseInt(pin.substring(2 * i, 2 * i + 2), 16);
        return result;
    }

    private boolean matches(X509Certificate cert, byte[] fingerprint) throws CertificateException {
        try {
            cert.checkValidity();
            return MessageDigest.isEqual(
                    fingerprint, MessageDigest.getInstance("SHA-256").digest(cert.getEncoded()));
        } catch (java.security.NoSuchAlgorithmException e) {
            throw new CertificateException(e);
        }
    }

    HttpsURLConnection open(String method, String target) throws Exception {
        byte[] expected = fingerprint();
        X509TrustManager trust = new X509TrustManager() {
            @Override
            public X509Certificate[] getAcceptedIssuers() {
                return new X509Certificate[0];
            }
            @Override
            public void checkClientTrusted(X509Certificate[] chain, String type) throws CertificateException {
                throw new CertificateException();
            }
            @Override
            public void checkServerTrusted(X509Certificate[] chain, String type) throws CertificateException {
                if (chain == null || chain.length == 0 || !matches(chain[0], expected))
                    throw new CertificateException("Сертификат Mac изменился");
            }
        };
        SSLContext tls = SSLContext.getInstance("TLS");
        tls.init(null, new TrustManager[] {trust}, null);
        URI authority = new URI("https", null, host, port, null, null, null);
        URI endpoint = new URI(authority.toASCIIString() + target);
        HttpsURLConnection connection = (HttpsURLConnection) endpoint.toURL().openConnection(Proxy.NO_PROXY);
        connection.setSSLSocketFactory(tls.getSocketFactory());
        // Identity comes from the out-of-band certificate pin in the Mac's invitation.
        connection.setHostnameVerifier((name, session) -> {
            if (!endpoint.getHost().equalsIgnoreCase(name))
                return false;
            try {
                return matches((X509Certificate) session.getPeerCertificates()[0], expected);
            } catch (Exception e) {
                return false;
            }
        });
        connection.setInstanceFollowRedirects(false);
        connection.setUseCaches(false);
        connection.setConnectTimeout(8000);
        connection.setReadTimeout(12000);
        connection.setRequestMethod(method);
        connection.setRequestProperty("Accept", "application/json");
        if (token != null)
            connection.setRequestProperty("Authorization", "Bearer " + token);
        return connection;
    }

    JSONObject request(String method, String path, JSONObject body) throws Exception {
        HttpsURLConnection connection = open(method, path);
        try {
            if (body != null) {
                byte[] bytes = body.toString().getBytes(StandardCharsets.UTF_8);
                connection.setDoOutput(true);
                connection.setFixedLengthStreamingMode(bytes.length);
                connection.setRequestProperty("Content-Type", "application/json; charset=utf-8");
                try (OutputStream output = connection.getOutputStream()) {
                    output.write(bytes);
                }
            }
            int status = connection.getResponseCode();
            if (status < 200 || status >= 300)
                throw new ApiError(status);
            if (status == 204)
                return new JSONObject();
            try (InputStream input = connection.getInputStream();
                    ByteArrayOutputStream out = new ByteArrayOutputStream()) {
                byte[] buffer = new byte[8192];
                int count;
                while ((count = input.read(buffer)) != -1) {
                    if (out.size() + count > 512 * 1024)
                        throw new IOException();
                    out.write(buffer, 0, count);
                }
                return new JSONObject(out.toString("UTF-8"));
            }
        } finally {
            connection.disconnect();
        }
    }
}
