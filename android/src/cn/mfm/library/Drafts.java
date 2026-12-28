package cn.mfm.library;

import android.content.*;
import android.database.Cursor;
import android.net.Uri;
import android.provider.OpenableColumns;
import android.webkit.MimeTypeMap;
import java.io.*;
import java.nio.file.Files;
import java.nio.file.StandardCopyOption;
import java.util.*;
import javax.net.ssl.HttpsURLConnection;
import org.json.*;
import static java.nio.charset.StandardCharsets.UTF_8;

/** Only copies in app-private storage are owned by this class. Never delete a provider URI. */
final class Drafts {
    private final File root;
    private final Context context;
    private final Connection connection;
    private final Set<String> sending = new HashSet<>();
    volatile String progress = "";
    Drafts(Context ctx, Connection c) {
        context = ctx;
        root = new File(ctx.getFilesDir(), "drafts");
        root.mkdirs();
        connection = c;
    }
    static String kind(String name) throws IOException {
        String ext = name.substring(name.lastIndexOf('.') + 1).toLowerCase(Locale.ROOT);
        if (ext.matches("png|jpg|jpeg|bmp|webp|avif")) return "image";
        if (ext.equals("gif")) return "animation";
        if (ext.matches("mp4|mov|webm|mkv|avi|wmv|flv")) return "video";
        if (ext.matches("mp3|wav|flac|ogg|m4a|aac")) return "audio";
        throw new IOException("暂不支持此文件格式：" + name);
    }
    private String name(Uri uri, Set<String> names) throws Exception {
        if (!"content".equals(uri.getScheme())) throw new IOException("只接受系统选择器提供的文件");
        ContentResolver resolver = context.getContentResolver();
        String name = null;
        try (Cursor cursor = resolver.query(uri,new String[]{OpenableColumns.DISPLAY_NAME},null,null,null)) {
            if (cursor != null && cursor.moveToFirst()) name = cursor.getString(0);
        }
        if (name == null) name = "媒体";
        name = name.replaceAll("[\\\\/:*?\"<>|\\p{Cntrl}]", "_").trim().replaceAll("[. ]+$", "");
        if (name.lastIndexOf('.') <= 0) {
            String ext = MimeTypeMap.getSingleton().getExtensionFromMimeType(resolver.getType(uri));
            if (ext != null) name += "." + ext;
        }
        if (name.matches("(?i)(con|prn|nul|aux|lpt[1-9]|com[1-9])\\..*")) name = "_" + name;
        int dot = name.lastIndexOf('.');
        if (dot <= 0) throw new IOException("无法识别格式：" + name);
        String base = name.substring(0,Math.min(dot,80)), suffix = name.substring(dot);
        name = base + suffix;
        for (int i=2; !names.add(name.toLowerCase(Locale.ROOT)); i++) name=base+" ("+i+")"+suffix;
        return name;
    }
    private File folder(String id) throws IOException {
        if (!id.matches("[a-f0-9]{32}")) throw new IOException("无效的暂存编号");
        return new File(root,id);
    }
    static void write(File target, JSONObject value) throws Exception {
        File tmp = new File(target.getParentFile(),target.getName()+".new");
        try (FileOutputStream out = new FileOutputStream(tmp)) {
            out.write(value.toString().getBytes(UTF_8));
            out.getFD().sync();
        }
        Files.move(tmp.toPath(),target.toPath(),StandardCopyOption.ATOMIC_MOVE,StandardCopyOption.REPLACE_EXISTING);
    }
    private synchronized JSONObject load(String id) throws Exception {
        try (InputStream in = new FileInputStream(new File(folder(id),"batch.json"))) {
            return new JSONObject(new String(Connection.read(in, 32*1024*1024),UTF_8));
        }
    }
    private synchronized void save(String id, JSONObject obj) throws Exception {
        write(new File(folder(id),"batch.json"),obj);
    }
    String stage(List<Uri> uris) throws Exception {
        if (uris.isEmpty() || uris.size() > 500) throw new IOException("每次请选择 1 至 500 个文件");
        if (list().length() >= 50) throw new IOException("请先处理已有的 50 批暂存");
        String id = Connection.random().substring(0,32);
        File dir = folder(id);
        File media = new File(dir,"files");
        if (!media.mkdirs()) throw new IOException("无法创建手机暂存目录");
        JSONArray items = new JSONArray();
        Set<String> names = new HashSet<>();
        try {
            byte[] buf = new byte[128*1024];
            for (Uri uri : uris) {
                String file = name(uri,names);
                String type = kind(file);
                progress = "正在暂存 " + (items.length()+1) + " / " + uris.size();
                File target = new File(media,file);
                try (InputStream in = context.getContentResolver().openInputStream(uri);
                     FileOutputStream out = new FileOutputStream(target)) {
                    if (in == null) throw new IOException("无法打开 " + file);
                    long size = 0;
                    for (int n; (n=in.read(buf)) != -1;) {
                        if ((size+=n) > 8L*1024*1024*1024) throw new IOException("文件超过 8 GiB");
                        out.write(buf,0,n);
                    }
                    if (size == 0) throw new IOException("空文件：" + file);
                }
                items.put(new JSONObject().put("file",file).put("original_name",file).put("media_type",type)
                    .put("received_ms",System.currentTimeMillis())
                    .put("alias","").put("notes","").put("description","").put("favorite",false)
                    .put("links",new JSONArray()).put("tags",new JSONArray()).put("authors",new JSONArray()));
            }
            save(id,new JSONObject().put("upload_id",id).put("items",items).put("captured",false)
                .put("group_mode","individual").put("group_name",items.getJSONObject(0).getString("file")));
            return id;
        } catch (Exception e) {
            discard(id);
            throw e;
        } finally { progress = ""; }
    }
    synchronized JSONArray list() throws Exception {
        JSONArray result = new JSONArray();
        File[] dirs=root.listFiles();
        if (dirs!=null) for (File dir : dirs) {
            if (!dir.getName().matches("[a-f0-9]{32}") || !new File(dir,"batch.json").exists()) continue;
            JSONArray items = load(dir.getName()).getJSONArray("items");
            result.put(new JSONObject().put("id",dir.getName()).put("count",items.length())
                    .put("name",items.getJSONObject(0).getString("file")).put("busy",sending.contains(dir.getName())));
        }
        return result;
    }
    File file(String id, String name) throws Exception {
        if (name.contains("/") || name.contains("\\") || name.equals("..") || name.equals(".")) throw new IOException("文件名无效");
        File f = new File(new File(folder(id),"files"),name);
        if (!f.isFile()) throw new IOException("未找到暂存文件");
        return f;
    }
    private void discard(String id) throws IOException {
        File dir = folder(id);
        File media = new File(dir,"files");
        File[] files = media.listFiles();
        if (files!=null) for (File f : files) Files.deleteIfExists(f.toPath());
        Files.deleteIfExists(media.toPath());
        Files.deleteIfExists(new File(dir,"batch.json.new").toPath());
        Files.deleteIfExists(new File(dir,"batch.json").toPath());
        Files.deleteIfExists(dir.toPath());
    }
    synchronized JSONObject edit(String route,JSONObject body) throws Exception {
        String id=body.getString("upload_id");
        if (sending.contains(id)) throw new IOException("本批次正在上传，请等待完成。");
        JSONObject data=load(id);
        switch (route) {
            case "/api/editor/upload": return data;
            case "/api/editor/draft":
                if (data.optBoolean("transferring") && !body.toString().equals(data.optString("draft")))
                    data.put("transfer_modified",true);
                data.put("draft",body); save(id,data); break;
            case "/api/editor/remove-item":
                JSONArray rows=data.getJSONArray("items");
                if (rows.length()<=1) throw new IOException("请取消整个批次");
                String name=body.getString("file");
                for (int i=0;i<rows.length();i++) {
                    if (name.equals(rows.getJSONObject(i).getString("file"))) {
                        rows.remove(i);
                        if (data.optBoolean("transferring")) data.put("transfer_modified",true);
                        save(id,data);
                        file(id,name).delete();
                        break;
                    }
                }
                break;
            case "/api/upload/discard": discard(id); break;
            default: throw new IOException("暂存文件请在确认导入后再使用电脑端 AI。");
        }
        return new JSONObject();
    }
    JSONObject submit(JSONObject body, Offline copies, boolean handoff) throws Exception {
        String id = body.getString("upload_id");
        synchronized (this) {
            if (!sending.add(id)) throw new IOException("正在上传，请勿重复提交");
        }
        String remote=null;
        Connection.Peer peer=null;
        boolean submitted=false;
        try {
            JSONObject local=load(id);
            peer=connection.get();
            if (local.optBoolean("transferring")) {
                JSONObject receipt=peer.json("/api/phone/receipt",new JSONObject().put("client_id",id));
                if (receipt.optBoolean("pending")) {
                    if (local.optBoolean("transfer_modified"))
                        throw new IOException("电脑已收到先前的草稿，手机另有修改。请核对两份草稿后再决定保留哪一份。");
                    if (!handoff) throw new IOException("电脑已收到此批次，请先完成交接，再从电脑待导入列表打开。");
                    discard(id);
                    return receipt;
                }
            }
            if (local.has("task")) {
                JSONObject previous=waitFor(peer,local.getString("task"));
                if (success(previous)) {
                    discard(id);
                    copies.sync();
                    return new JSONObject().put("finished",previous);
                }
            }
            JSONArray items=local.getJSONArray("items");
            remote=peer.json("/api/upload/start",new JSONObject()).getString("upload_id");
            byte[] buf=new byte[128*1024];
            for (int i=0;i<items.length();i++) {
                JSONObject item=items.getJSONObject(i);
                String name=item.getString("file");
                File source=file(id,name);
                HttpsURLConnection c=peer.open("/api/upload/file?id="+remote+"&name="+Uri.encode(name),true);
                try {
                    c.setRequestProperty("Content-Type","application/octet-stream");
                    // Legacy drafts also contain a fresh private copy, never the original URI.
                    c.setRequestProperty("X-MFM-Received-Ms",Long.toString(item.optLong("received_ms",source.lastModified())));
                    c.setFixedLengthStreamingMode(source.length());
                    try (InputStream in=new FileInputStream(source); OutputStream out=c.getOutputStream()) {
                        long done=0;
                        for (int n;(n=in.read(buf))!=-1;) {
                            out.write(buf,0,n);
                            done+=n;
                            progress="上传 "+(i+1)+" / "+items.length()+"  ·  "+(100*done/source.length())+"%";
                        }
                    }
                    if (Connection.result(c).getLong("received")!=source.length()) throw new IOException("上传未完成");
                } finally { c.disconnect(); }
            }
            if (handoff) {
                progress="电脑正在保存待导入草稿";
                save(id,local.put("transferring",true).put("transfer_modified",false));
                JSONObject request=new JSONObject().put("upload_id",remote).put("client_id",id)
                        .put("count",items.length()).put("draft",local.optJSONObject("draft"));
                JSONObject receipt=peer.json("/api/phone/transfer",request);
                if (!receipt.optBoolean("pending")) throw new IOException("电脑未确认保存，手机暂存已保留");
                submitted=true;
                discard(id);
                return receipt;
            }
            progress="电脑正在入库";
            body.put("upload_id",remote);
            JSONObject result=peer.json("/api/editor/save",body);
            if (result.has("tag_conflicts")) return result;
            String task=result.getString("task_id");
            submitted=true;
            save(id,local.put("task",task));
            JSONObject done=waitFor(peer,task);
            if (success(done)) {
                discard(id);
                copies.sync();
            } else {
                submitted=false;
            }
            return new JSONObject().put("finished",done);
        } finally {
            if (!submitted && remote!=null) {
                try { peer.json("/api/upload/discard",new JSONObject().put("upload_id",remote)); }
                catch (Exception ignored) { /* A disconnected PC can still recover its own draft. */ }
            }
            synchronized (this) { sending.remove(id); }
            progress="";
        }
    }
    private boolean success(JSONObject task) {
        if (!"completed".equals(task.optString("status"))) return false;
        JSONObject result=task.optJSONObject("result");
        if (result==null || !result.has("imported")) return false;
        JSONArray failures=result.optJSONArray("failed");
        return failures==null || failures.length()==0;
    }
    private JSONObject waitFor(Connection.Peer peer,String id) throws Exception {
        for (;;) {
            JSONArray tasks=peer.json("/api/tasks?id="+id,null).getJSONArray("items");
            if (tasks.length()==0) return new JSONObject().put("status","failed").put("message","电脑任务已过期，请重试");
            JSONObject task=tasks.getJSONObject(0);
            String status=task.getString("status");
            if (!status.equals("queued") && !status.equals("running")) return task;
            progress="电脑正在入库 · "+task.optInt("progress")+"%";
            Thread.sleep(500);
        }
    }
}
