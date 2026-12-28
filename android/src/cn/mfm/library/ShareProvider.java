package cn.mfm.library;

import android.content.*;
import android.database.*;
import android.net.Uri;
import android.os.ParcelFileDescriptor;
import android.provider.OpenableColumns;
import java.io.*;

/** Non-exported. Only the individual URI granted by the Android chooser can be read. */
public final class ShareProvider extends ContentProvider {
    private static final String AUTHORITY="cn.mfm.library.share";

    static Intent chooser(File file) {
        Uri uri=Uri.parse("content://"+AUTHORITY+ShareFiles.path(file));
        Intent send=new Intent(Intent.ACTION_SEND).setType(ShareFiles.mime(file))
            .putExtra(Intent.EXTRA_STREAM,uri)
            .addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION);
        send.setClipData(ClipData.newRawUri("",uri));
        return Intent.createChooser(send,"分享媒体");
    }
    @Override public boolean onCreate() { return true; }
    private File resolve(Uri uri) throws FileNotFoundException {
        if (!"content".equals(uri.getScheme()) || !AUTHORITY.equals(uri.getAuthority()) ||
                uri.getQuery()!=null || uri.getFragment()!=null) throw new FileNotFoundException();
        try { return ShareFiles.resolve(getContext().getCacheDir(),uri.getEncodedPath()); }
        catch (IOException e) { throw new FileNotFoundException(); }
    }
    @Override public String getType(Uri uri) {
        try { return ShareFiles.mime(resolve(uri)); }
        catch (FileNotFoundException e) { return null; }
    }
    @Override public Cursor query(Uri uri,String[] projection,String selection,String[] args,String order) {
        File file;
        try { file=resolve(uri); }
        catch (FileNotFoundException e) { return null; }
        String[] columns=projection==null ? new String[]{OpenableColumns.DISPLAY_NAME,OpenableColumns.SIZE} : projection;
        MatrixCursor cursor=new MatrixCursor(columns,1);
        MatrixCursor.RowBuilder row=cursor.newRow();
        for (String column:columns) {
            if (OpenableColumns.DISPLAY_NAME.equals(column)) row.add(uri.getLastPathSegment());
            else if (OpenableColumns.SIZE.equals(column)) row.add(file.length());
            else row.add(null);
        }
        return cursor;
    }
    @Override public ParcelFileDescriptor openFile(Uri uri,String mode) throws FileNotFoundException {
        if (!"r".equals(mode)) throw new FileNotFoundException();
        return ParcelFileDescriptor.open(resolve(uri),ParcelFileDescriptor.MODE_READ_ONLY);
    }
    @Override public Uri insert(Uri uri,ContentValues values) { throw new UnsupportedOperationException(); }
    @Override public int update(Uri uri,ContentValues values,String where,String[] args) { throw new UnsupportedOperationException(); }
    @Override public int delete(Uri uri,String where,String[] args) { throw new UnsupportedOperationException(); }
}
