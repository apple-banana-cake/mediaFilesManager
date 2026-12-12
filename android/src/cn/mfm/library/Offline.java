package cn.mfm.library;

import android.content.*;
import android.database.Cursor;
import android.database.sqlite.SQLiteDatabase;
import java.io.*;
import java.nio.file.*;
import java.security.*;
import java.util.concurrent.*;
import javax.net.ssl.HttpsURLConnection;
import org.json.*;

/** App-private, read-only offline copies. Prune only after a complete, stable manifest. */
final class Offline {
    private final Connection connection;
    private final SharedPreferences prefs;
    private final File folder;
    private final SQLiteDatabase db;
    private final ExecutorService worker=Executors.newSingleThreadExecutor();
    private volatile boolean busy, again;
    private volatile String status="";
    private volatile long generation;
    Offline(Context ctx,Connection c) {
        connection=c;
        folder=new File(ctx.getFilesDir(),"offline");
        folder.mkdirs();
        prefs=ctx.getSharedPreferences("scope",Context.MODE_PRIVATE);
        db=ctx.openOrCreateDatabase("offline.db",Context.MODE_PRIVATE,null);
        db.execSQL("CREATE TABLE IF NOT EXISTS copies(id INTEGER PRIMARY KEY, name TEXT, kind TEXT, digest TEXT, size INTEGER, stamp INTEGER, mime TEXT)");
    }
    synchronized JSONObject state() throws Exception {
        JSONObject s=new JSONObject().put("scope",new JSONObject(prefs.getString("scope","{}")))
                .put("busy",busy).put("message",status);
        try (Cursor r=db.rawQuery("SELECT count(*),coalesce(sum(size),0) FROM copies",null)) {
            r.moveToFirst();
            return s.put("count",r.getInt(0)).put("size",r.getLong(1));
        }
    }
    synchronized void set(JSONObject selection) throws Exception {
        for (String key:new String[]{"items","tags","groups"}) {
            JSONArray ids=selection.optJSONArray(key);
            if (ids==null) continue;
            if (ids.length()>1000) throw new IOException("每类最多选择 1000 项");
            for (int i=0;i<ids.length();i++) if (ids.getLong(i)<=0) throw new IOException("无效的选择");
        }
        prefs.edit().putString("scope",selection.toString()).apply();
        generation++;
        sync();
    }
    synchronized void sync() {
        if (busy) { again=true; return; }
        if (worker.isShutdown() || connection.pin().isEmpty()) return;
        busy=true;
        status="正在核对离线范围…";
        worker.execute(()->{
            try { refresh(generation); }
            catch (Exception e) { status="更新未完成，已保留现有副本。"+e.getMessage(); }
            finally {
                synchronized (this) {
                    busy=false;
                    if (again) { again=false; sync(); }
                }
            }
        });
    }
    private void refresh(long version) throws Exception {
        JSONObject state=state(), scope=state.getJSONObject("scope");
        boolean selected=scope.optBoolean("all") || scope.optBoolean("favorites");
        for (String key:new String[]{"items","groups","tags"})
            selected|=scope.has(key) && scope.getJSONArray(key).length()>0;
        if (!selected && state.getInt("count")==0) { status="未开启离线保存"; return; }
        Connection.Peer peer=connection.get();
        long stamp=System.currentTimeMillis(), after=0, revision=-1;
        int count=0;
        for (;;) {
            JSONObject page=peer.json("/phone/files",scope.put("after",after));
            if (revision<0) revision=page.getLong("revision");
            if (revision!=page.getLong("revision")) throw new IOException("媒体库已变化，请再更新一次。");
            JSONArray rows=page.getJSONArray("items");
            if (rows.length()==0) break;
            for (int i=0;i<rows.length();i++) {
                if (generation!=version || Thread.interrupted()) return;
                JSONObject row=rows.getJSONObject(i);
                after=row.getLong("id");
                String hash=row.isNull("digest")?"":row.getString("digest");
                String title=row.isNull("alias")?"":row.getString("alias");
                if (title.isEmpty()) title=row.optString("original_name","未命名");
                File target=media(after);
                String old=null;
                try (Cursor r=db.rawQuery("SELECT digest FROM copies WHERE id=?",new String[]{""+after})) {
                    if (r.moveToFirst()) old=r.getString(0);
                }
                if (!target.isFile() || hash.isEmpty() || !hash.equals(old)) {
                    status="正在保存第 "+(count+1)+" 件 · "+title;
                    download(peer,"/media/"+after,target,hash,true);
                    try { download(peer,"/thumb/"+after,thumb(after),"",false); }
                    catch (IOException e) { thumb(after).delete(); }
                }
                String mime=row.getString("mime");
                String kind=mime.startsWith("video/")?"video":row.getString("media_type");
                db.execSQL("INSERT OR REPLACE INTO copies VALUES(?,?,?,?,?,?,?)",new Object[]{
                    after,title,kind,hash,target.length(),stamp,mime});
                count++;
            }
        }
        synchronized (this) {
            if (version!=generation) return;
            clearOld(stamp);
            status="已更新 "+count+" 件离线媒体";
        }
    }
    private void download(Connection.Peer peer,String path,File target,String hash,boolean reserve) throws Exception {
        HttpsURLConnection c=peer.open(path,false);
        File partial=new File(folder,target.getName()+".part");
        try {
            if (c.getResponseCode()!=200) throw new IOException("文件不可用");
            long size=c.getContentLengthLong();
            if (size<0 || (reserve && size+64*1024*1024>folder.getUsableSpace())) throw new IOException("本机可用空间不足");
            MessageDigest digest=MessageDigest.getInstance("SHA-256");
            try (InputStream in=c.getInputStream(); FileOutputStream out=new FileOutputStream(partial)) {
                byte[] buf=new byte[128*1024];
                for (int n;(n=in.read(buf))!=-1;) {
                    if (Thread.currentThread().isInterrupted()) throw new InterruptedIOException();
                    out.write(buf,0,n);
                    digest.update(buf,0,n);
                }
            }
            if (partial.length()!=size || (!hash.isEmpty() && !Connection.hex(digest.digest()).equals(hash)))
                throw new IOException("副本校验失败");
            Files.move(partial.toPath(),target.toPath(),StandardCopyOption.ATOMIC_MOVE,StandardCopyOption.REPLACE_EXISTING);
        } finally { c.disconnect(); partial.delete(); }
    }
    private void clearOld(long stamp) throws IOException {
        for (;;) {
            try (Cursor r=db.rawQuery("SELECT id FROM copies WHERE stamp!=? LIMIT 60",new String[]{""+stamp})) {
                if (!r.moveToFirst()) return;
                do {
                    long id=r.getLong(0);
                    Files.deleteIfExists(media(id).toPath());
                    Files.deleteIfExists(thumb(id).toPath());
                    db.delete("copies","id=?",new String[]{""+id});
                } while (r.moveToNext());
            }
        }
    }
    synchronized void clear() throws Exception {
        if (busy) throw new IOException("请等待离线更新完成");
        clearOld(-1);
        prefs.edit().clear().apply();
        status="";
    }
    File media(long id) { return new File(folder,id+".media"); }
    File thumb(long id) { return new File(folder,id+".jpg"); }
    String mime(long id) {
        try (Cursor r=db.rawQuery("SELECT mime FROM copies WHERE id=?",new String[]{""+id})) {
            if (r.moveToFirst()) return r.getString(0);
        }
        return "application/octet-stream";
    }
    JSONArray page(long offset) throws Exception {
        JSONArray list=new JSONArray();
        try (Cursor r=db.rawQuery("SELECT id,name,kind FROM copies ORDER BY id DESC LIMIT 60 OFFSET ?",
                new String[]{""+Math.max(0,offset)})) {
            while (r.moveToNext()) list.put(new JSONObject().put("id",r.getLong(0))
                    .put("name",r.getString(1)).put("kind",r.getString(2)));
        }
        return list;
    }
    void close() {
        generation++;
        worker.shutdownNow();
        new Thread(()->{
            try { if (worker.awaitTermination(90,TimeUnit.SECONDS)) db.close(); }
            catch (InterruptedException ignored) { Thread.currentThread().interrupt(); }
        }).start();
    }
}
