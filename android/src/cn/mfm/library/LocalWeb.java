package cn.mfm.library;

import android.net.Uri;
import android.webkit.MimeTypeMap;
import java.io.*;
import java.net.*;
import java.util.*;
import java.util.concurrent.*;
import java.util.regex.*;
import javax.net.ssl.HttpsURLConnection;
import org.json.*;
import static java.nio.charset.StandardCharsets.*;

/** Per-process WebView origin. The TLS credential and the phone files never enter JavaScript. */
final class LocalWeb implements Closeable {
    final MainActivity activity;
    final Connection connection;
    final Offline offline;
    final Drafts drafts;
    private final ServerSocket server;
    private final ThreadPoolExecutor pool = new ThreadPoolExecutor(12,12,0,TimeUnit.SECONDS,
            new ArrayBlockingQueue<>(24));
    final String host,origin,cookie;
    private final Set<Socket> active=Collections.synchronizedSet(new HashSet<>());
    LocalWeb(MainActivity a) throws Exception {
        activity=a;
        connection=new Connection(a);
        drafts=new Drafts(a,connection);
        offline=new Offline(a,connection);
        server=new ServerSocket(0,32,InetAddress.getByName("127.0.0.1"));
        host="127.0.0.1:"+server.getLocalPort();
        origin="http://"+host;
        cookie="mfm="+Connection.random();
        new Thread(this::listen,"WebView-local").start();
    }
    private void listen() {
        while (!server.isClosed()) {
            try {
                Socket s=server.accept();
                active.add(s);
                try { pool.execute(()->serve(s)); }
                catch (RejectedExecutionException e) { active.remove(s); s.close(); }
            } catch (IOException e) { if (server.isClosed()) break; }
        }
    }
    public void close() throws IOException {
        server.close();
        synchronized (active) { for (Socket s:active) s.close(); }
        pool.shutdownNow();
        offline.close();
    }
    private void serve(Socket socket) {
        try (Socket s=socket) {
            s.setSoTimeout(20000);
            Request req=new Request(s);
            try { req.handle(); }
            catch (Exception e) {
                if (!req.sent) req.json(400,new JSONObject().put("error",message(e)));
            }
        } catch (Exception ignored) { /* navigation and cancelled media requests */ }
        finally { active.remove(socket); }
    }
    static String message(Exception e) {
        if (e instanceof javax.net.ssl.SSLException) return "电脑证书校验失败，请核对地址和配对信息。";
        if (e instanceof SocketTimeoutException || e instanceof SocketException)
            return "暂时无法连接，请检查同一局域网、电脑服务和防火墙。";
        return e.getMessage()==null?"操作失败，请重试":e.getMessage();
    }
    static String line(InputStream in) throws IOException {
        ByteArrayOutputStream out=new ByteArrayOutputStream();
        for (;;) {
            int b=in.read();
            if (b==-1 || out.size()>65536) throw new IOException("请求头无效");
            if (b=='\n') return out.toString("ISO-8859-1").trim();
            out.write(b);
        }
    }
    static void pipe(InputStream in,OutputStream out,long remaining) throws IOException {
        boolean exact=remaining!=Long.MAX_VALUE;
        byte[] buffer=new byte[65536];
        while (remaining>0) {
            int read=in.read(buffer,0,(int)Math.min(buffer.length,remaining));
            if (read<0) {
                if (exact) throw new EOFException("传输中断，文件不完整");
                break;
            }
            out.write(buffer,0,read);
            remaining-=read;
        }
    }
    static String mime(String file) {
        if (file.endsWith(".js")) return "text/javascript";
        if (file.endsWith(".svg")) return "image/svg+xml";
        if (file.endsWith(".webp")) return "image/webp";
        String ext=file.substring(file.lastIndexOf('.')+1).toLowerCase(Locale.ROOT);
        String m=MimeTypeMap.getSingleton().getMimeTypeFromExtension(ext);
        return m==null?"application/octet-stream":m;
    }
    final class Request {
        final InputStream in;
        final OutputStream out;
        final Map<String,String> headers=new TreeMap<>(String.CASE_INSENSITIVE_ORDER);
        boolean sent,head;
        Request(Socket s) throws IOException {
            in=new BufferedInputStream(s.getInputStream());
            out=s.getOutputStream();
        }
        void header(int code,String type,long size,String extra) throws Exception {
            sent=true;
            String text="HTTP/1.1 "+code+" "+(code==206?"Partial Content":code==200?"OK":"Error")+"\r\n"+
                "Content-Type: "+type+"\r\nCache-Control: no-store\r\nConnection: close\r\n"+
                "Content-Security-Policy: default-src 'self'; img-src 'self' data: blob:; media-src 'self' blob:; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'none'\r\n"+
                "X-Content-Type-Options: nosniff\r\nReferrer-Policy: same-origin\r\nCross-Origin-Resource-Policy: same-origin\r\n"+
                (size>=0?"Content-Length: "+size+"\r\n":"")+extra+"\r\n";
            out.write(text.getBytes(ISO_8859_1));
        }
        void json(int code,JSONObject obj) throws Exception {
            byte[] data=obj.toString().getBytes(UTF_8);
            header(code,"application/json; charset=utf-8",data.length,"");
            if (!head) out.write(data);
        }
        void localFile(File file,String type) throws Exception {
            if (!file.isFile()) { header(404,"text/plain",0,""); return; }
            long size=file.length(),start=0,end=size-1;
            int code=200;
            String extra="Accept-Ranges: bytes\r\n";
            String range=headers.get("Range");
            if (range!=null) {
                Matcher m=Pattern.compile("bytes=(\\d*)-(\\d*)").matcher(range);
                if (!m.matches() || (m.group(1).isEmpty() && m.group(2).isEmpty())) start=size;
                else if (m.group(1).isEmpty()) start=Math.max(0,size-Long.parseLong(m.group(2)));
                else {
                    start=Long.parseLong(m.group(1));
                    if (!m.group(2).isEmpty()) end=Math.min(end,Long.parseLong(m.group(2)));
                }
                if (start>end) { header(416,type,0,"Content-Range: bytes */"+size+"\r\n"); return; }
                code=206;
                extra+="Content-Range: bytes "+start+"-"+end+"/"+size+"\r\n";
            }
            try (FileInputStream src=new FileInputStream(file)) {
                header(code,type,end-start+1,extra);
                src.getChannel().position(start);
                if (!head) pipe(src,out,end-start+1);
            }
        }
        void handle() throws Exception {
            String[] first=line(in).split(" ");
            if (first.length!=3 || !first[0].matches("GET|HEAD|POST")) return;
            boolean post=first[0].equals("POST");
            head=first[0].equals("HEAD");
            for (int i=0;;i++) {
                String h=line(in);
                if (h.isEmpty()) break;
                int split=h.indexOf(':');
                if (split<=0 || i>=64) return;
                headers.put(h.substring(0,split),h.substring(split+1).trim());
            }
            if (!host.equals(headers.get("Host")) || !Arrays.asList(headers.getOrDefault("Cookie","").split(";\\s*")).contains(cookie)
                    || (post && !origin.equals(headers.get("Origin"))) || headers.containsKey("Transfer-Encoding")
                    || !first[1].startsWith("/") || first[1].startsWith("//")) {
                header(403,"text/plain",0,""); return;
            }
            String target=first[1];
            Uri uri=Uri.parse(target);
            String path=uri.getPath();
            if (path==null || path.contains("\\") || path.contains("/../")) throw new IOException("请求无效");
            byte[] data=null;
            JSONObject body=new JSONObject();
            if (post) {
                int length=Integer.parseInt(headers.getOrDefault("Content-Length","0"));
                if (target.equals("/api/tools/run")) {
                    if (length<6 || length>512*1024*1024+65540 ||
                        !"application/octet-stream".equalsIgnoreCase(headers.get("Content-Type")))
                        throw new IOException("工具文件无效或合计超过 512 MiB");
                    proxy(target,in,length);
                    return;
                }
                if (target.equals("/phone/save-frame") || target.equals("/phone/save-clip")) {
                    boolean frame=target.endsWith("frame");
                    if (length<1 || length>(frame?12:1)*1024*1024) throw new IOException("片段或画面大小无效");
                    data=new byte[length];
                    new DataInputStream(in).readFully(data);
                    activity.saveSample(data,frame);
                    json(200,new JSONObject());
                    return;
                }
                if (length<0 || length>8*1024*1024) throw new IOException("请求过大");
                data=new byte[length];
                new DataInputStream(in).readFully(data);
                if (data.length>0) body=new JSONObject(new String(data,UTF_8));
            }
            if (path.startsWith("/phone/")) { phone(path,uri,post,body); return; }
            if (post && body.optString("upload_id","").matches("[0-9a-f]{32}")) {
                if (path.equals("/api/editor/save") || path.equals("/api/editor/handoff"))
                    json(200,drafts.submit(body,offline,path.equals("/api/editor/handoff")));
                else json(200,drafts.edit(path,body));
                return;
            }
            if (path.startsWith("/staged/") && !path.startsWith("/staged/pc-")) {
                String[] parts=path.split("/",4);
                localFile(drafts.file(parts[2],parts[3]),mime(parts[3]));
                return;
            }
            if (!post && (path.equals("/") || path.matches("/[a-zA-Z0-9-]+\\.(html|js|css|svg)") ||
                    path.matches("/guide-images/[a-zA-Z0-9-]+\\.webp"))) {
                String asset=path.equals("/")?"index.html":path.substring(1);
                try (InputStream src=activity.getAssets().open(asset)) {
                    header(200,mime(asset),-1,"");
                    if (!head) pipe(src,out,Long.MAX_VALUE);
                }
                return;
            }
            proxy(target,post?new ByteArrayInputStream(data):null,post?data.length:0);
        }
        void phone(String path, Uri uri, boolean post, JSONObject body) throws Exception {
            // WebView's loopback port (and hence localStorage origin) changes at launch.
            if (path.equals("/phone/pins")) {
                android.content.SharedPreferences prefs=activity.getPreferences(0);
                if (post) {
                    JSONArray pins=body.getJSONArray("pins");
                    if (pins.length()>128 || pins.toString().length()>4096) throw new IOException("置顶列表过长");
                    prefs.edit().putString("tool-pins",pins.toString()).apply();
                }
                json(200,new JSONObject().put("pins",new JSONArray(prefs.getString("tool-pins","[]"))));
                return;
            }
            if (!post) {
                if (path.equals("/phone/state")) {
                    json(200,offline.state().put("address",connection.address()).put("drafts",drafts.list())
                            .put("shared",activity.sharedLink).put("paired",!connection.pin().isEmpty()).put("progress",drafts.progress)); return;
                }
                if (path.equals("/phone/page")) {
                    json(200,new JSONObject().put("items",offline.page(Long.parseLong(uri.getQueryParameter("offset")))));return;
                }
                if (path.matches("/phone/(file|thumb)/[0-9]+")) {
                    long id=Long.parseLong(uri.getLastPathSegment());
                    if (path.contains("/thumb/")) localFile(offline.thumb(id),"image/jpeg");
                    else localFile(offline.media(id),offline.mime(id));
                    return;
                }
                throw new IOException("未知请求");
            }
            switch(path) {
                case "/phone/update":
                    json(200,AppUpdate.check(activity,connection.get()));
                    return;
                case "/phone/install":
                    String digest=body.getString("sha256");
                    if (!digest.matches("[0-9a-f]{64}")) throw new IOException("请重新检查更新");
                    if (!activity.getPackageManager().canRequestPackageInstalls()) {
                        activity.requestInstallAccess();
                        json(200,new JSONObject().put("permission",true));return;
                    }
                    AppUpdate.install(activity,connection.get(),digest);
                    break;
                case "/phone/connect":
                    connection.connect(body.optString("address",connection.address()),body.optString("code"));
                    offline.sync();
                    break;
                case "/phone/forget":
                    if (drafts.list().length()!=0) throw new IOException("请先完成或取消手机暂存中的导入");
                    offline.clear();
                    connection.forget();
                    break;
                case "/phone/shared":
                    if (activity.sharedLink.equals(body.optString("url"))) activity.sharedLink="";
                    break;
                case "/phone/share":
                    long id=body.getLong("id");
                    int members=body.has("members") ? body.getInt("members") : 0;
                    boolean copy=body.optBoolean("offline");
                    if (id<=0 || (body.has("members") && (members<=0 || copy)))
                        throw new IOException("请选择有效的媒体或非空组");
                    activity.share(id,members,copy ? null : connection.get());
                    break;
                case "/phone/pick": activity.select(body.optBoolean("album")); break;
                case "/phone/scope": offline.set(body); break;
                case "/phone/sync": offline.sync(); break;
                case "/phone/clear": offline.clear(); break;
                case "/phone/progress": json(200,new JSONObject().put("text",drafts.progress));return;
                default: throw new IOException("未知操作");
            }
            json(200,new JSONObject());
        }
        void proxy(String target,InputStream body,int length) throws Exception {
            HttpsURLConnection c=connection.get().open(target,body!=null);
            try {
                for (String key:new String[]{"X-Library-Page","Range"})
                    if (headers.containsKey(key)) c.setRequestProperty(key,headers.get(key));
                if (head) c.setRequestMethod("HEAD");
                if (body!=null) {
                    if (target.equals("/api/tools/run")) c.setRequestProperty("Content-Type","application/octet-stream");
                    c.setFixedLengthStreamingMode(length);
                    try (OutputStream dest=c.getOutputStream()) { pipe(body,dest,length); }
                }
                int code=c.getResponseCode();
                String extra="";
                for (String h:new String[]{"Content-Range","Accept-Ranges","Content-Disposition"})
                    if (c.getHeaderField(h)!=null) extra+=h+": "+c.getHeaderField(h)+"\r\n";
                try (InputStream src=code>=400?c.getErrorStream():c.getInputStream()) {
                    header(code,c.getContentType(),c.getContentLengthLong(),extra);
                    if (src!=null && !head) pipe(src,out,Long.MAX_VALUE);
                }
            } finally { c.disconnect(); }
        }
    }
}
