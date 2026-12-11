package app.sputnik.companion;

import android.util.Base64;
import java.io.*;
import java.net.*;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.security.SecureRandom;
import java.util.*;
import java.util.concurrent.*;
import javax.net.ssl.HttpsURLConnection;

/** Loopback transport for WebView form posts, fetch and streaming responses. */
final class CabinetProxy implements Closeable {
    private static final int MAX_UPLOAD = 32 * 1024 * 1024;
    private static final long MAX_DOWNLOAD = 64L * 1024 * 1024;
    private static final String CSP = "default-src 'self'; script-src 'self' 'unsafe-inline'; "
            + "style-src 'self' 'unsafe-inline'; connect-src 'self'; img-src 'self' data: blob:; "
            + "font-src 'self' data:; media-src 'self' blob:; object-src 'none'; "
            + "frame-src 'none'; frame-ancestors 'none'; base-uri 'self'; form-action 'self'";
    private final MacClient mac;
    private final ServerSocket listener;
    private final ExecutorService workers =
            new ThreadPoolExecutor(8, 8, 0, TimeUnit.SECONDS, new ArrayBlockingQueue<>(32));
    private final Set<Socket> active = Collections.synchronizedSet(new HashSet<>());
    private final Set<HttpsURLConnection> upstreams = Collections.synchronizedSet(new HashSet<>());
    final String authority, origin, cookie;
    private volatile boolean closed;

    CabinetProxy(MacClient mac) throws IOException {
        this.mac = mac;
        listener = new ServerSocket(0, 24, InetAddress.getByName("127.0.0.1"));
        authority = "127.0.0.1:" + listener.getLocalPort();
        origin = "http://" + authority;
        byte[] secret = new byte[32];
        new SecureRandom().nextBytes(secret);
        cookie = "sputnik_web_" + listener.getLocalPort() + "="
                + Base64.encodeToString(secret, Base64.URL_SAFE | Base64.NO_PADDING | Base64.NO_WRAP);
        new Thread(this::accept, "sputnik-cabinet-loopback").start();
    }

    private void accept() {
        while (!closed) {
            try {
                Socket peer = listener.accept();
                active.add(peer);
                try {
                    if (closed)
                        throw new RejectedExecutionException();
                    workers.execute(() -> handle(peer));
                } catch (RejectedExecutionException busy) {
                    active.remove(peer);
                    peer.close();
                }
            } catch (IOException failure) {
                break;
            }
        }
    }

    private void handle(Socket peer) {
        try (Socket socket = peer) {
            socket.setSoTimeout(15000);
            BufferedInputStream input = new BufferedInputStream(socket.getInputStream());
            OutputStream output = socket.getOutputStream();
            try {
                String[] start = line(input, 8192).split(" ", -1);
                if (start.length != 3 || !start[2].equals("HTTP/1.1"))
                    throw new Invalid(400);
                String method = start[0], target = start[1];
                if (!Arrays.asList("GET", "HEAD", "POST", "PUT", "PATCH", "DELETE").contains(method))
                    throw new Invalid(405);
                if (!validTarget(target))
                    throw new Invalid(400);
                Map<String, String> fields = headers(input);
                if (!authority.equals(fields.get("host")) || !authenticated(fields))
                    throw new Invalid(403);
                relay(method, target, fields, input, output);
            } catch (Invalid invalid) {
                error(output, invalid.status);
            }
        } catch (IOException ignored) {
            // The WebView cancels in-flight resources on navigation.
        } finally {
            active.remove(peer);
        }
    }

    private boolean authenticated(Map<String, String> fields) {
        String cookies = fields.get("cookie");
        if (cookies == null)
            return false;
        String from = fields.get("origin");
        if (from != null && !origin.equals(from))
            return false;
        String site = fields.get("sec-fetch-site");
        if (site != null && !site.equals("same-origin") && !site.equals("none"))
            return false;
        String referer = fields.get("referer");
        if (referer != null && !referer.startsWith(origin + "/"))
            return false;
        for (String value : cookies.split(";")) {
            if (MessageDigest.isEqual(cookie.getBytes(StandardCharsets.US_ASCII),
                        value.trim().getBytes(StandardCharsets.US_ASCII)))
                return true;
        }
        return false;
    }

    static boolean validTarget(String target) {
        try {
            URI parsed = new URI(target);
            String path = parsed.getRawPath(), decoded = parsed.getPath();
            if (path == null || !path.startsWith("/") || path.contains("//") || parsed.isAbsolute()
                    || parsed.getRawAuthority() != null || parsed.getRawFragment() != null
                    || !parsed.normalize().getRawPath().equals(path) || decoded.contains("\\")
                    || decoded.contains("%") || path.toLowerCase(Locale.ROOT).contains("%2f"))
                return false;
            for (String part : decoded.split("/"))
                if (part.equals(".") || part.equals(".."))
                    return false;
            for (int i = 0; i < decoded.length(); i++)
                if (Character.isISOControl(decoded.charAt(i)))
                    return false;
            return true;
        } catch (URISyntaxException bad) {
            return false;
        }
    }

    private static final class Invalid extends IOException {
        final int status;
        Invalid(int status) {
            this.status = status;
        }
    }

    private static String line(InputStream input, int limit) throws IOException {
        ByteArrayOutputStream data = new ByteArrayOutputStream();
        while (data.size() < limit) {
            int value = input.read();
            if (value < 0)
                throw new EOFException();
            if (value == '\r') {
                if (input.read() != '\n')
                    throw new Invalid(400);
                return data.toString("ISO-8859-1");
            }
            if (value == '\n' || value == 0)
                throw new Invalid(400);
            data.write(value);
        }
        throw new Invalid(431);
    }

    private static Map<String, String> headers(InputStream input) throws IOException {
        Map<String, String> fields = new HashMap<>();
        int size = 0;
        while (fields.size() < 96) {
            String row = line(input, 16384);
            if (row.isEmpty())
                return fields;
            size += row.length();
            int colon = row.indexOf(':');
            if (size > 65536 || colon <= 0)
                throw new Invalid(400);
            String key = row.substring(0, colon).toLowerCase(Locale.ROOT);
            if (!key.matches("[a-z0-9_-]+") || fields.containsKey(key))
                throw new Invalid(400);
            String value = row.substring(colon + 1).trim();
            if (!value.chars().allMatch(c -> c >= 32 && c != 127))
                throw new Invalid(400);
            fields.put(key, value);
        }
        throw new Invalid(431);
    }

    private static long length(String value) throws Invalid {
        if (!value.matches("[0-9]{1,10}"))
            throw new Invalid(400);
        return Long.parseLong(value);
    }

    private static void copy(InputStream input, OutputStream output, long count) throws IOException {
        byte[] buffer = new byte[16384];
        while (count > 0) {
            int read = input.read(buffer, 0, (int) Math.min(count, buffer.length));
            if (read < 0)
                throw new EOFException();
            output.write(buffer, 0, read);
            count -= read;
        }
    }

    private static void body(HttpsURLConnection remote, InputStream input, String size, String transfer)
            throws IOException {
        if (size != null && transfer != null)
            throw new Invalid(400);
        if (size != null) {
            long bytes = length(size);
            if (bytes > MAX_UPLOAD)
                throw new Invalid(413);
            if (bytes == 0)
                return;
            remote.setDoOutput(true);
            remote.setFixedLengthStreamingMode(bytes);
            try (OutputStream out = remote.getOutputStream()) {
                copy(input, out, bytes);
            }
        } else if (transfer != null) {
            if (!"chunked".equalsIgnoreCase(transfer))
                throw new Invalid(400);
            // The Mac endpoint expects Content-Length. Bound chunked requests before forwarding.
            ByteArrayOutputStream payload = new ByteArrayOutputStream();
            while (true) {
                String chunk = line(input, 64);
                if (!chunk.matches("[0-9a-fA-F]{1,8}"))
                    throw new Invalid(400);
                long bytes = Long.parseLong(chunk, 16);
                if (bytes + payload.size() > MAX_UPLOAD)
                    throw new Invalid(413);
                if (bytes > 0)
                    copy(input, payload, bytes);
                if (!line(input, 2).isEmpty())
                    throw new Invalid(400);
                if (bytes == 0)
                    break;
            }
            if (payload.size() > 0) {
                remote.setDoOutput(true);
                remote.setFixedLengthStreamingMode(payload.size());
                try (OutputStream out = remote.getOutputStream()) {
                    payload.writeTo(out);
                }
            }
        }
    }

    private void relay(String method, String target, Map<String, String> fields, InputStream input,
            OutputStream output) throws IOException {
        HttpsURLConnection remote = null;
        boolean started = false;
        try {
            remote = mac.open(method, "/v1/cabinet" + target);
            upstreams.add(remote);
            if (closed)
                return;
            remote.setReadTimeout(180000);
            remote.setRequestProperty("Accept-Encoding", "identity");
            for (String key : Arrays.asList("accept", "content-type", "range")) {
                if (fields.containsKey(key))
                    remote.setRequestProperty(key, fields.get(key));
            }
            if (method.equals("GET") || method.equals("HEAD")) {
                if (fields.containsKey("transfer-encoding")
                        || !"0".equals(fields.getOrDefault("content-length", "0")))
                    throw new Invalid(400);
            } else {
                body(remote, input, fields.get("content-length"), fields.get("transfer-encoding"));
            }
            int code = remote.getResponseCode();
            if (code == 401 || code == 403 || (code >= 500 && target.equals("/"))) {
                error(output, code);
                return;
            }
            if (remote.getContentLengthLong() > MAX_DOWNLOAD)
                throw new Invalid(413);
            StringBuilder head = new StringBuilder("HTTP/1.1 " + code + " Response\r\nConnection: close\r\n");
            head.append("Cache-Control: no-store\r\nReferrer-Policy: same-origin\r\nX-Content-Type-Options: "
                        + "nosniff\r\n");
            head.append("Content-Security-Policy: ").append(CSP).append("\r\n");
            if (code >= 300 && code < 400 && code != 304) {
                String where = remote.getHeaderField("Location");
                if (where == null || !validTarget(where))
                    throw new Invalid(502);
                if (where.startsWith("/v1/cabinet/"))
                    where = where.substring("/v1/cabinet".length());
                head.append("Location: ").append(where).append("\r\n");
            }
            for (String key :
                    Arrays.asList("Content-Type", "Content-Disposition", "Accept-Ranges", "Content-Range")) {
                String value = remote.getHeaderField(key);
                if (value != null && value.indexOf('\r') < 0 && value.indexOf('\n') < 0)
                    head.append(key).append(": ").append(value).append("\r\n");
            }
            head.append("\r\n");
            started = true;
            output.write(head.toString().getBytes(StandardCharsets.ISO_8859_1));
            if (method.equals("HEAD") || code == 204 || code == 304)
                return;
            InputStream response = code >= 400 ? remote.getErrorStream() : remote.getInputStream();
            if (response == null)
                return;
            long received = 0;
            try (InputStream data = response) {
                int n;
                byte[] buffer = new byte[16384];
                while ((n = data.read(buffer)) >= 0) {
                    received += n;
                    if (received > MAX_DOWNLOAD)
                        return;
                    output.write(buffer, 0, n);
                }
            }
        } catch (Invalid failure) {
            throw failure;
        } catch (Exception failure) {
            if (!started)
                error(output, 503);
        } finally {
            if (remote != null) {
                upstreams.remove(remote);
                remote.disconnect();
            }
        }
    }

    private static void error(OutputStream out, int status) throws IOException {
        String text = status == 401 || status == 403
                ? "Доступ к кабинету не подтверждён. Проверьте подключение телефона в настройках Mac."
                : "Кабинет Mac недоступен. Нажмите «Быстрый ввод», чтобы сохранить задачу или заметку на телефоне.";
        String html = "<!doctype html><html lang=ru><meta charset=utf-8><meta name=viewport "
                      + "content='width=device-width, initial-scale=1'>"
                + "<body style='background:#101d21;color:#effbf5;font:17px "
                  + "sans-serif;padding:24px'><h2>Спутник</h2><p>"
                + text + "</p><a style='color:#8be0c1' href='/'>Повторить</a></body></html>";
        byte[] bytes = html.getBytes(StandardCharsets.UTF_8);
        out.write(("HTTP/1.1 " + status + " Error\r\nContent-Type: text/html; charset=utf-8\r\nContent-Length: "
                + bytes.length + "\r\nCache-Control: no-store\r\nConnection: close\r\n\r\n")
                          .getBytes(StandardCharsets.US_ASCII));
        out.write(bytes);
    }

    @Override
    public void close() {
        closed = true;
        try {
            listener.close();
        } catch (IOException ignored) {
        }
        workers.shutdownNow();
        synchronized (active) {
            for (Socket peer : active) try {
                    peer.close();
                } catch (IOException ignored) {
                }
        }
        synchronized (upstreams) {
            for (HttpsURLConnection remote : upstreams) remote.disconnect();
        }
    }
}
