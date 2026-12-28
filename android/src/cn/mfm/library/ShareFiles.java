package cn.mfm.library;

import java.io.*;
import java.util.*;
import java.util.regex.*;
import java.util.zip.*;
import javax.net.ssl.HttpsURLConnection;
import org.json.*;

/** Prepare a private, short-lived copy. Never use a library name or an HTTP filename. */
final class ShareFiles {
    private static final long TTL=60*60*1000L;
    private static final String TOKEN="[0-9a-f]{32}";
    private static final Pattern PATH=Pattern.compile("/("+TOKEN+")/media(\\.[a-z0-9]{2,4})");
    static final class LowSpace extends IOException {}
    private static final String[][] FORMATS={
        {"jpg","image/jpeg","image/jpg"},{"png","image/png","image/x-png"},{"gif","image/gif"},
        {"webp","image/webp"},{"avif","image/avif"},{"bmp","image/bmp","image/x-ms-bmp"},
        {"mp4","video/mp4"},{"mkv","video/x-matroska","video/matroska"},{"avi","video/x-msvideo","video/avi"},
        {"mov","video/quicktime"},{"webm","video/webm"},{"wmv","video/x-ms-wmv"},{"flv","video/x-flv"},
        {"mp3","audio/mpeg","audio/mp3"},{"m4a","audio/mp4","audio/x-m4a","audio/m4a"},
        {"wav","audio/wav","audio/x-wav","audio/vnd.wave"},{"flac","audio/flac","audio/x-flac"},
        {"aac","audio/aac","audio/x-aac","audio/vnd.dlna.adts"},{"ogg","audio/ogg","application/ogg","audio/vorbis"}
    };
    private final File folder;
    private final byte[] buffer=new byte[128*1024];
    ShareFiles(File cache) { folder=new File(cache,"shares"); }

    private static String extension(String mime,InputStream in) throws IOException {
        if (mime!=null) {
            String type=mime.split(";",2)[0].trim();
            for (String[] format:FORMATS)
                for (int i=1;i<format.length;i++)
                    if (type.equalsIgnoreCase(format[i])) return format[0];
        }
        // Windows may send FLV as application/octet-stream.
        in.mark(3);
        boolean flv=in.read()=='F' && in.read()=='L' && in.read()=='V';
        in.reset();
        return flv ? "flv" : "bin";
    }
    static String mime(File file) {
        String ext=file.getName().substring(file.getName().lastIndexOf('.')+1);
        if (ext.equals("zip")) return "application/zip";
        for (String[] format:FORMATS) if (ext.equals(format[0])) return format[1];
        return "application/octet-stream";
    }
    static String path(File file) {
        return "/"+file.getName().replace(".","/media.");
    }
    static File resolve(File cache,String path) throws IOException {
        Matcher match=PATH.matcher(path==null ? "" : path);
        if (!match.matches() || match.group(2).equals(".part")) throw new FileNotFoundException();
        File root=new File(cache,"shares").getCanonicalFile();
        File file=new File(root,match.group(1)+match.group(2));
        if (!file.getCanonicalFile().equals(file) || !file.isFile() || file.lastModified()<System.currentTimeMillis()-TTL)
            throw new FileNotFoundException();
        return file;
    }
    static void prune(File cache) {
        File[] files=new File(cache,"shares").listFiles((dir,name)->name.matches(TOKEN+"\\.[a-z0-9]{2,4}"));
        if (files==null) return;
        Arrays.sort(files,Comparator.comparingLong(File::lastModified).reversed());
        long cutoff=System.currentTimeMillis()-TTL;
        for (int i=0;i<files.length;i++)
            if (files[i].lastModified()<cutoff || (i>=5 && !files[i].getName().endsWith(".part"))) files[i].delete();
    }

    private interface Writer { String write(OutputStream out) throws Exception; }
    private File prepare(Writer writer) throws Exception {
        if (!folder.isDirectory() && !folder.mkdirs()) throw new IOException("无法创建分享缓存");
        prune(folder.getParentFile());
        String token=UUID.randomUUID().toString().replace("-","");
        File pending=new File(folder,token+".part");
        try {
            String ext;
            try (OutputStream out=new BufferedOutputStream(new FileOutputStream(pending))) {
                ext=writer.write(out);
            }
            checkCancelled();
            File ready=new File(folder,token+"."+ext);
            if (!pending.renameTo(ready)) throw new IOException("无法完成分享");
            return ready;
        } finally { pending.delete(); }
    }
    private static void checkCancelled() throws InterruptedIOException {
        if (Thread.currentThread().isInterrupted()) throw new InterruptedIOException();
    }
    private void copy(InputStream in,long size,OutputStream out) throws IOException {
        if (size<=0) throw new IOException("媒体不可用");
        if (size>folder.getUsableSpace()-64*1024*1024) throw new LowSpace();
        while (size>0) {
            checkCancelled();
            int n=in.read(buffer,0,(int)Math.min(buffer.length,size));
            if (n<0) throw new EOFException("媒体不完整");
            out.write(buffer,0,n);
            size-=n;
        }
    }
    File offline(File source,String mime) throws Exception {
        return prepare(out->{
            try (FileInputStream file=new FileInputStream(source); BufferedInputStream in=new BufferedInputStream(file)) {
                String ext=extension(mime,in);
                copy(in,file.getChannel().size(),out);
                return ext;
            }
        });
    }
    private String download(Connection.Peer peer,long id,OutputStream out,int number) throws Exception {
        checkCancelled();
        HttpsURLConnection c=peer.open("/media/"+id,false);
        try {
            if (c.getResponseCode()!=200) throw new IOException("媒体不可用");
            try (BufferedInputStream in=new BufferedInputStream(c.getInputStream())) {
                String ext=extension(c.getContentType(),in);
                if (out instanceof ZipOutputStream) {
                    ZipEntry entry=new ZipEntry(String.format(Locale.ROOT,"%06d.%s",number,ext));
                    entry.setTime(315619200000L); // Fixed date, independent of the source and import time.
                    ((ZipOutputStream)out).putNextEntry(entry);
                }
                copy(in,c.getContentLengthLong(),out);
                return ext;
            }
        } finally { c.disconnect(); }
    }
    File single(Connection.Peer peer,long id) throws Exception {
        return prepare(out->download(peer,id,out,0));
    }

    interface Members { List<Long> load() throws Exception; }
    interface Progress { void show(int index); }
    static List<Long> members(Connection.Peer peer,long group,int count) throws Exception {
        Set<Long> ids=new LinkedHashSet<>();
        while (ids.size()<count) {
            checkCancelled();
            JSONObject page=peer.json("/api/members?id="+group+"&limit=60&offset="+ids.size(),null);
            JSONArray rows=page.getJSONArray("items");
            if (page.getInt("offset")!=ids.size() || page.getInt("total")!=count ||
                    rows.length()==0 || rows.length()>count-ids.size()) throw new IOException("组已变化");
            for (int i=0;i<rows.length();i++) {
                JSONObject row=rows.getJSONObject(i);
                long id=row.getLong("id");
                if (id<=0 || row.optInt("missing")!=0 || row.optBoolean("missing") || !ids.add(id))
                    throw new IOException("组成员不可用");
            }
        }
        return new ArrayList<>(ids);
    }
    File group(Connection.Peer peer,Members members,Progress progress) throws Exception {
        return prepare(out->{
            List<Long> ids=members.load();
            if (ids.isEmpty()) throw new IOException("组中没有媒体");
            try (ZipOutputStream zip=new ZipOutputStream(out)) {
                zip.setLevel(Deflater.NO_COMPRESSION);
                int index=0;
                for (long id:ids) {
                    progress.show(++index);
                    download(peer,id,zip,index);
                    zip.closeEntry();
                }
            }
            if (!ids.equals(members.load())) throw new IOException("组已变化");
            return "zip";
        });
    }
}
