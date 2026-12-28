package cn.mfm.library;

import java.io.*;
import java.net.*;
import java.util.List;
import javax.net.ssl.*;
import static java.nio.charset.StandardCharsets.UTF_8;

/** Execute the APK's TLS code on a host JDK. No Android system APIs are invoked. */
public class PhoneTransport {
    public static void main(String[] args) throws Exception {
        String address=args[0], expected=args[1];
        ProxySelector blocked = new ProxySelector() {
            public List<Proxy> select(URI uri) {
                throw new AssertionError("LAN request consulted the proxy selector: " + uri.getScheme());
            }
            public void connectFailed(URI uri, SocketAddress sa, IOException e) {
                throw new AssertionError("LAN request tried to connect through a proxy");
            }
        };
        ProxySelector.setDefault(blocked);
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
        checkShares(saved,new File(args[4]),Long.parseLong(args[5]),Long.parseLong(args[6]));
        File temp=File.createTempFile("mfm-update-test-",".apk");
        try {
            int size=Integer.parseInt(args[3]);
            saved.downloadUpdate(temp,size,args[2]);
            if (!Connection.hash(java.nio.file.Files.readAllBytes(temp.toPath())).equals(args[2]))
                throw new AssertionError("Update bytes changed");
            try {
                saved.downloadUpdate(temp,size+1,args[2]);
                throw new AssertionError("Wrong download length accepted");
            } catch (IOException expectedFailure) {}
        } finally { temp.delete(); }
        try {
            new Connection.Peer(address,Connection.random(),token).open("/phone/ready",false).getResponseCode();
            throw new AssertionError("A different certificate was accepted");
        } catch (SSLHandshakeException expectedFailure) {}
        if (ProxySelector.getDefault()!=blocked) throw new AssertionError("Changed proxy defaults");
        System.out.println("Direct pairing, reconnect, proxy isolation and certificate mismatch passed");
    }

    private static void checkShares(Connection.Peer peer,File cache,long first,long second) throws Exception {
        ShareFiles shares=new ShareFiles(cache);
        File sample=new File(cache,"private-source.flv");
        java.nio.file.Files.write(sample.toPath(),new byte[]{'F','L','V',1,5});
        File flv=shares.offline(sample,"application/octet-stream");
        if (!ShareFiles.path(flv).endsWith("/media.flv") ||
                java.nio.file.Files.mismatch(sample.toPath(),flv.toPath())!=-1) throw new AssertionError("FLV header lost");
        flv.delete();
        File audio=shares.offline(sample,"audio/vnd.dlna.adts");
        if (!ShareFiles.path(audio).endsWith("/media.aac")) throw new AssertionError("AAC MIME");
        audio.delete();
        File copy=shares.single(peer,first);
        String path=ShareFiles.path(copy);
        if (!path.matches("/[a-f0-9]{32}/media\\.png") || !ShareFiles.mime(copy).equals("image/png") ||
                !ShareFiles.resolve(cache,path).equals(copy.getCanonicalFile())) throw new AssertionError(path);
        File offline=shares.offline(copy,"image/png");
        if (java.nio.file.Files.mismatch(copy.toPath(),offline.toPath())!=-1) throw new AssertionError("Copy changed");
        File pending=new File(copy.getParentFile(),copy.getName().replace(".png",".part"));
        pending.createNewFile();
        for (String bad:List.of(ShareFiles.path(pending),path+"/../x",path.replace("media.","../"),path.replace("media.","%2e%2e/"),
                path.replace(".png",".jpg"),"/../../auth")) {
            try {
                ShareFiles.resolve(cache,bad);
                throw new AssertionError("Unexpected access: "+bad);
            } catch (FileNotFoundException expected) {}
        }
        pending.delete();
        offline.setLastModified(System.currentTimeMillis()-7200000);
        try {
            ShareFiles.resolve(cache,ShareFiles.path(offline));
            throw new AssertionError("Expired copy accessible");
        } catch (FileNotFoundException expected) {}
        List<Long> ids=List.of(first,second);
        java.util.ArrayList<Integer> steps=new java.util.ArrayList<>();
        File zip=shares.group(peer,()->ids,steps::add);
        if (!ShareFiles.path(zip).endsWith("/media.zip") || !ShareFiles.mime(zip).equals("application/zip") ||
                offline.exists() || !steps.equals(List.of(1,2))) throw new AssertionError("ZIP preparation");
        try {
            shares.group(peer,()->List.of(first,999999L),index->{});
            throw new AssertionError("Missing member accepted");
        } catch (IOException expected) {}
        try {
            steps.clear();
            shares.group(peer,()->steps.isEmpty()?ids:List.of(second,first),steps::add);
            throw new AssertionError("Changed group accepted");
        } catch (IOException expected) {}
        try {
            shares.group(peer,()->ids,index->{if (index==2) Thread.currentThread().interrupt();});
            throw new AssertionError("Cancellation ignored");
        } catch (InterruptedIOException expected) { Thread.interrupted(); }
    }
}
