package cn.mfm.library;

import android.content.Context;
import android.content.SharedPreferences;
import android.os.Build;
import android.security.keystore.KeyGenParameterSpec;
import android.security.keystore.KeyProperties;
import android.util.Base64;

import org.json.JSONObject;
import java.io.*;
import java.net.*;
import java.security.*;
import java.security.cert.CertificateException;
import java.security.cert.X509Certificate;
import java.util.Locale;
import javax.crypto.*;
import javax.crypto.spec.*;
import javax.net.ssl.*;
import static java.nio.charset.StandardCharsets.UTF_8;

/** A separate TLS context for each pinned computer. No process-wide changes to trust. */
final class Connection {
    private final SharedPreferences prefs;
    private volatile Peer peer;
    static final class Peer {
        final String address, pin, token;
        final SSLSocketFactory factory;
        Peer(String address, String pin, String token) throws Exception {
            this.address = address;
            this.pin = pin;
            this.token = token;
            factory = new DirectTls(tls(new Pin(pin)));
        }
        HttpsURLConnection open(String path, boolean post) throws Exception {
            if (!path.matches("/(api|media|thumb|preview|site-icon|author-avatar|download|phone|staged|staged-avatar)/[^\\r\\n#]*"))
                throw new IOException("请求地址无效");
            HttpsURLConnection c = (HttpsURLConnection)new URL("https://" + address + path).openConnection(Proxy.NO_PROXY);
            c.setSSLSocketFactory(factory);
            c.setHostnameVerifier((host, session) -> {
                try { return pin.equals(hash(session.getPeerCertificates()[0].getEncoded())); }
                catch (Exception e) { return false; }
            });
            c.setInstanceFollowRedirects(false);
            c.setConnectTimeout(5000);
            c.setReadTimeout(path.equals("/phone/update") ? 4000 : path.startsWith("/api/ai/") ? 300000 : 60000);
            c.setUseCaches(false);
            c.setRequestProperty("Accept-Encoding", "identity");
            if (token != null) c.setRequestProperty("Authorization", "Bearer " + token);
            if (post) {
                c.setDoOutput(true);
                c.setRequestMethod("POST");
                c.setRequestProperty("Content-Type", "application/json");
            }
            return c;
        }
        JSONObject json(String path, JSONObject body) throws Exception {
            HttpsURLConnection c = open(path, body != null);
            try {
                if (body != null) {
                    byte[] bytes = body.toString().getBytes(UTF_8);
                    c.setFixedLengthStreamingMode(bytes.length);
                    try (OutputStream out = c.getOutputStream()) { out.write(bytes); }
                }
                return result(c);
            } finally { c.disconnect(); }
        }
        void downloadUpdate(File target, long size, String expected) throws Exception {
            if (size<=0 || size>128L*1024*1024 || !expected.matches("[0-9a-f]{64}"))
                throw new IOException("更新信息无效");
            HttpsURLConnection c=open("/phone/update.apk?sha256="+expected,false);
            try {
                if (c.getResponseCode()!=200 || c.getContentLengthLong()!=size)
                    throw new IOException("安装包已变化，请重新检查更新");
                MessageDigest digest=MessageDigest.getInstance("SHA-256");
                try (InputStream in=c.getInputStream(); OutputStream out=new FileOutputStream(target)) {
                    byte[] buffer=new byte[65536];
                    for (int n; (n=in.read(buffer))!=-1;) {
                        size-=n;
                        if (size<0) throw new IOException("安装包长度不符");
                        digest.update(buffer,0,n);
                        out.write(buffer,0,n);
                    }
                }
                if (size!=0 || !expected.equals(hex(digest.digest())))
                    throw new IOException("下载不完整或安装包校验失败，请重试");
            } finally { c.disconnect(); }
        }
    }

    static JSONObject result(HttpsURLConnection c) throws Exception {
        int code = c.getResponseCode();
        try (InputStream in = code == 200 ? c.getInputStream() : c.getErrorStream()) {
            if (in == null) throw new IOException("电脑未响应，请重新连接");
            JSONObject r = new JSONObject(new String(read(in, 32 * 1024 * 1024), UTF_8));
            if (code != 200) throw new IOException(r.optString("error", "电脑请求失败"));
            return r;
        }
    }
    static byte[] read(InputStream in, int max) throws IOException {
        ByteArrayOutputStream out = new ByteArrayOutputStream();
        byte[] buf = new byte[16384];
        for (int n; (n=in.read(buf)) != -1;) {
            if (out.size() + n > max) throw new IOException("响应过大");
            out.write(buf, 0, n);
        }
        return out.toByteArray();
    }
    static String hex(byte[] data) {
        final String alphabet = "0123456789abcdef";
        StringBuilder out = new StringBuilder();
        for (byte b : data) out.append(alphabet.charAt((b & 255) >> 4)).append(alphabet.charAt(b & 15));
        return out.toString();
    }
    static String hash(byte[] input) throws Exception {
        return hex(MessageDigest.getInstance("SHA-256").digest(input));
    }
    static String random() {
        byte[] data = new byte[32];
        new SecureRandom().nextBytes(data);
        return hex(data);
    }
    static String proof(String code, String message) throws Exception {
        Mac mac = Mac.getInstance("HmacSHA256");
        mac.init(new SecretKeySpec(code.getBytes(UTF_8), "HmacSHA256"));
        return hex(mac.doFinal(message.getBytes(UTF_8)));
    }
    private static final class Pin implements X509TrustManager {
        private final String expected;
        volatile String seen;
        Pin(String expected) { this.expected = expected; }
        public void checkClientTrusted(X509Certificate[] c, String a) throws CertificateException {
            throw new CertificateException();
        }
        public void checkServerTrusted(X509Certificate[] chain, String type) throws CertificateException {
            if (chain == null || chain.length == 0) throw new CertificateException();
            chain[0].checkValidity();
            try { seen = hash(chain[0].getEncoded()); }
            catch (Exception e) { throw new CertificateException(e); }
            // The discovery handshake is deliberately rejected before sending any request.
            if (!seen.equals(expected)) throw new CertificateException("电脑证书不匹配");
        }
        public X509Certificate[] getAcceptedIssuers() { return new X509Certificate[0]; }
    }
    private static SSLSocketFactory tls(Pin pin) throws Exception {
        SSLContext ctx = SSLContext.getInstance("TLS");
        ctx.init(null, new TrustManager[]{pin}, null);
        return ctx.getSocketFactory();
    }
    // Use layered TLS only. An unconnected SSLSocket may consult a system SOCKS
    // selector when connected, even if the HTTPS URL was opened with NO_PROXY.
    private static final class DirectTls extends SSLSocketFactory {
        private final SSLSocketFactory delegate;
        DirectTls(SSLSocketFactory factory) { delegate=factory; }
        public String[] getDefaultCipherSuites() { return delegate.getDefaultCipherSuites(); }
        public String[] getSupportedCipherSuites() { return delegate.getSupportedCipherSuites(); }
        public Socket createSocket(Socket socket,String host,int port,boolean close) throws IOException {
            return delegate.createSocket(socket,host,port,close);
        }
        public Socket createSocket(String host,int port,InetAddress local,int bindPort) throws IOException {
            Socket socket=new Socket(Proxy.NO_PROXY);
            try {
                if (local!=null || bindPort!=0) socket.bind(new InetSocketAddress(local,bindPort));
                socket.connect(new InetSocketAddress(host,port),5000);
                return createSocket(socket,host,port,true);
            } catch (IOException | RuntimeException e) {
                socket.close();
                throw e;
            }
        }
        public Socket createSocket(String host,int port) throws IOException {
            return createSocket(host,port,null,0);
        }
        public Socket createSocket(InetAddress host,int port) throws IOException {
            return createSocket(host.getHostAddress(),port);
        }
        public Socket createSocket(InetAddress host,int port,InetAddress local,int bindPort) throws IOException {
            return createSocket(host.getHostAddress(),port,local,bindPort);
        }
    }
    private static String verifyAddress(String input) throws Exception {
        String s = input.trim();
        if (!s.matches("(10|192\\.168|172\\.(1[6-9]|2[0-9]|3[01]))\\.[0-9.]+:[0-9]{1,5}"))
            throw new IOException("请填写电脑显示的局域网地址和端口");
        String[] parts = s.split(":");
        String[] ip = parts[0].split("\\.", -1);
        if (ip.length != 4 || Integer.parseInt(parts[1]) > 65535) throw new IOException("地址无效");
        for (String v : ip)
            if (!v.matches("0|[1-9][0-9]{0,2}") || Integer.parseInt(v)>255) throw new IOException("地址无效");
        return s;
    }
    static String probe(String address) throws Exception {
        Pin pin = new Pin(null);
        String[] parts = address.split(":");
        int port = Integer.parseInt(parts[1]);
        // Match Peer.open even when a system SOCKS proxy is configured.
        try (Socket direct = new Socket(Proxy.NO_PROXY)) {
            direct.connect(new InetSocketAddress(parts[0], port), 5000);
            try (SSLSocket s = (SSLSocket)tls(pin).createSocket(direct, parts[0], port, true)) {
                s.setSoTimeout(8000);
                try { s.startHandshake(); }
                catch (SSLException e) { if (pin.seen == null) throw e; }
            }
        }
        if (pin.seen == null) throw new IOException("未能读取电脑证书");
        return pin.seen;
    }

    Connection(Context context) {
        prefs = context.getSharedPreferences("computer", Context.MODE_PRIVATE);
    }
    private SecretKey key() throws Exception {
        String alias = "library-authorization";
        KeyStore ks = KeyStore.getInstance("AndroidKeyStore");
        ks.load(null);
        if (ks.containsAlias(alias)) return (SecretKey)ks.getKey(alias, null);
        KeyGenerator g = KeyGenerator.getInstance("AES", "AndroidKeyStore");
        g.init(new KeyGenParameterSpec.Builder(alias, KeyProperties.PURPOSE_ENCRYPT | KeyProperties.PURPOSE_DECRYPT)
                .setBlockModes(KeyProperties.BLOCK_MODE_GCM).setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_NONE).build());
        return g.generateKey();
    }
    private void persist(Peer p) throws Exception {
        Cipher cipher = Cipher.getInstance("AES/GCM/NoPadding");
        cipher.init(Cipher.ENCRYPT_MODE, key());
        cipher.updateAAD(p.pin.getBytes(UTF_8));
        byte[] sealed = cipher.doFinal(p.token.getBytes(UTF_8));
        if (!prefs.edit().putString("address",p.address).putString("pin",p.pin)
                .putString("iv",Base64.encodeToString(cipher.getIV(), Base64.NO_WRAP))
                .putString("auth",Base64.encodeToString(sealed, Base64.NO_WRAP)).commit())
            throw new IOException("无法保存本机配对信息");
        peer = p;
    }
    String address() { return prefs.getString("address",""); }
    String pin() { return prefs.getString("pin",""); }
    synchronized Peer get() throws Exception {
        if (peer == null) {
            if (address().isEmpty()) throw new IOException("请先连接电脑");
            Cipher cipher = Cipher.getInstance("AES/GCM/NoPadding");
            cipher.init(Cipher.DECRYPT_MODE, key(),
                    new GCMParameterSpec(128, Base64.decode(prefs.getString("iv",""),0)));
            cipher.updateAAD(pin().getBytes(UTF_8));
            peer = new Peer(verifyAddress(address()),pin(),new String(cipher.doFinal(
                    Base64.decode(prefs.getString("auth",""),0)),UTF_8));
        }
        return peer;
    }
    synchronized void connect(String addr, String code) throws Exception {
        String host = verifyAddress(addr);
        code = code.replaceAll("[\\s-]", "").toUpperCase(Locale.ROOT);
        Peer p;
        if (!code.isEmpty()) {
            if (!code.matches("[0-9A-F]{20}")) throw new IOException("请填写完整的 20 位配对码");
            String fingerprint = probe(host);
            if (!pin().isEmpty() && !pin().equals(fingerprint))
                throw new IOException("证书与上次不同。请核对电脑，处理待导入文件后再解除旧配对。");
            String token = random(), verifier = hash(token.getBytes(UTF_8));
            String message = ":" + fingerprint + ":" + verifier;
            JSONObject reply = new Peer(host, fingerprint, null).json("/phone/pair", new JSONObject()
                .put("name", Build.MODEL).put("verifier",verifier).put("proof", proof(code,"phone"+message)));
            if (!MessageDigest.isEqual(proof(code,"computer"+message).getBytes(UTF_8),
                                       reply.getString("proof").getBytes(UTF_8)))
                throw new IOException("电脑身份验证失败");
            p = new Peer(host,fingerprint,token);
            persist(p);
        } else {
            Peer old = get();
            p = old.address.equals(host) ? old : new Peer(host,old.pin,old.token);
        }
        if (!p.pin.equals(p.json("/phone/ready",null).getString("library"))) throw new IOException("媒体库不匹配");
        if (p != peer) persist(p);
    }
    synchronized void forget() {
        prefs.edit().clear().commit();
        peer = null;
    }
}
