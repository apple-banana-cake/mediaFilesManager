package cn.mfm.library;

import android.app.PendingIntent;
import android.content.*;
import android.content.pm.*;
import android.os.Build;
import android.widget.Toast;
import java.io.*;
import java.util.Arrays;
import org.json.JSONObject;

/** The paired computer can advertise an update. Only Android installs it. */
public final class AppUpdate extends BroadcastReceiver {
    private static final int SIGNERS=Build.VERSION.SDK_INT>=28 ?
        PackageManager.GET_SIGNING_CERTIFICATES : PackageManager.GET_SIGNATURES;

    private static long code(PackageInfo info) {
        return Build.VERSION.SDK_INT>=28 ? info.getLongVersionCode() : info.versionCode;
    }
    private static Signature[] signers(PackageInfo info) {
        if (Build.VERSION.SDK_INT<28) return info.signatures;
        return info.signingInfo==null ? null : info.signingInfo.getApkContentsSigners();
    }
    static JSONObject check(Context context, Connection.Peer peer) throws Exception {
        PackageInfo installed=context.getPackageManager().getPackageInfo(context.getPackageName(),0);
        JSONObject release=peer.json("/phone/update",null);
        return release.put("current",installed.versionName).put("currentCode",code(installed))
            .put("available",release.optLong("code",0)>code(installed));
    }

    static synchronized void install(Context context, Connection.Peer peer, String expected) throws Exception {
        JSONObject release=check(context,peer);
        if (!release.getBoolean("available") || !expected.equals(release.getString("sha256")))
            throw new IOException("版本已变化，请重新检查更新");
        File file=new File(context.getCacheDir(),"phone-update.apk");
        try {
            peer.downloadUpdate(file,release.getLong("size"),expected);
            PackageManager manager=context.getPackageManager();
            PackageInfo installed=manager.getPackageInfo(context.getPackageName(),SIGNERS);
            PackageInfo next=manager.getPackageArchiveInfo(file.getAbsolutePath(),SIGNERS);
            if (next==null || !installed.packageName.equals(next.packageName) ||
                    code(next)<=code(installed) || code(next)!=release.getLong("code") ||
                    !release.getString("version").equals(next.versionName))
                throw new IOException("安装包与此应用或所选版本不符");
            Signature[] trusted=signers(installed);
            if (trusted==null || trusted.length==0 || !Arrays.equals(trusted,signers(next)))
                throw new IOException("安装包签名与此应用不同，已停止更新。请使用原签名构建的版本。");
            submit(context,file);
        } finally { file.delete(); }
    }

    private static void submit(Context context, File file) throws Exception {
        PackageInstaller installer=context.getPackageManager().getPackageInstaller();
        PackageInstaller.SessionParams params=new PackageInstaller.SessionParams(
            PackageInstaller.SessionParams.MODE_FULL_INSTALL);
        params.setAppPackageName(context.getPackageName());
        params.setSize(file.length());
        if (Build.VERSION.SDK_INT>=31)
            params.setRequireUserAction(PackageInstaller.SessionParams.USER_ACTION_REQUIRED);
        int id=installer.createSession(params);
        try (PackageInstaller.Session session=installer.openSession(id)) {
            try (InputStream in=new FileInputStream(file); OutputStream out=session.openWrite("base.apk",0,file.length())) {
                LocalWeb.pipe(in,out,file.length());
                session.fsync(out);
            }
            // The installer fills in status and the confirmation intent. Keep
            // its mutable callback explicit and private to this application.
            Intent result=new Intent(context,AppUpdate.class);
            int flags=PendingIntent.FLAG_UPDATE_CURRENT | (Build.VERSION.SDK_INT>=31 ? PendingIntent.FLAG_MUTABLE : 0);
            session.commit(PendingIntent.getBroadcast(context,id,result,flags).getIntentSender());
        } catch (Exception error) {
            installer.abandonSession(id);
            throw error;
        }
    }

    @Override public void onReceive(Context context, Intent intent) {
        int status=intent.getIntExtra(PackageInstaller.EXTRA_STATUS,PackageInstaller.STATUS_FAILURE);
        if (status==PackageInstaller.STATUS_PENDING_USER_ACTION) {
            Intent confirm=intent.getParcelableExtra(Intent.EXTRA_INTENT);
            if (confirm!=null) {
                try { context.startActivity(confirm.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)); return; }
                catch (ActivityNotFoundException | SecurityException ignored) {}
            }
        }
        String message=status==PackageInstaller.STATUS_SUCCESS ? "更新完成" :
            status==PackageInstaller.STATUS_FAILURE_ABORTED ? "已取消更新" : "未完成更新，请检查系统安装权限与剩余空间";
        Toast.makeText(context,message,Toast.LENGTH_LONG).show();
    }
}
