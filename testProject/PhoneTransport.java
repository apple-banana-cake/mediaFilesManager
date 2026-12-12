package cn.mfm.library;

import java.io.*;
import java.util.Arrays;
import javax.net.ssl.*;
import static java.nio.charset.StandardCharsets.UTF_8;

/** Execute the APK's TLS code on a host JDK. No Android system APIs are invoked. */
public class PhoneTransport {
    public static void main(String[] args) throws Exception {
        String address=args[0], expected=args[1];
        String pin=Connection.probe(address);
        if (!pin.equals(expected)) throw new AssertionError("Wrong TLS identity");
        String secret=new BufferedReader(new InputStreamReader(System.in,UTF_8)).readLine();
        String token=Connection.random(), hash=Connection.hash(token.getBytes(UTF_8));
        String base=":"+pin+":"+hash;
        Connection.Peer pairing=new Connection.Peer(address,pin,null);
        HttpsURLConnection c=pairing.open("/phone/pair",true);
        byte[] body=("{\"name\":\"JVM\",\"verifier\":\""+hash+"\",\"proof\":\""+
                     Connection.proof(secret,"phone"+base)+"\"}").getBytes(UTF_8);
        c.setFixedLengthStreamingMode(body.length);
        try (OutputStream out=c.getOutputStream()) { out.write(body); }
        try (InputStream in=c.getInputStream()) {
            if (!new String(in.readAllBytes(), UTF_8).contains(Connection.proof(secret,"computer"+base)))
                throw new AssertionError("No computer proof");
        } finally { c.disconnect(); }
        Connection.Peer saved=new Connection.Peer(address,pin,token);
        c=saved.open("/phone/ready",false);
        if (c.getResponseCode()!=200) throw new AssertionError("Reconnect failed");
        c.disconnect();
        try {
            new Connection.Peer(address,Connection.random(),token).open("/phone/ready",false).getResponseCode();
            throw new AssertionError("A different certificate was accepted");
        } catch (SSLHandshakeException expectedFailure) {}
        System.out.println("Pair, reconnect and certificate mismatch passed");
    }
}
