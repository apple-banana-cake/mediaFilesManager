package cn.mfm.library;

import android.app.*;
import android.content.*;
import android.graphics.Bitmap;
import android.graphics.Color;
import android.net.Uri;
import android.os.*;
import android.provider.MediaStore;
import android.view.*;
import android.webkit.*;
import android.widget.*;
import java.io.*;
import java.util.*;
import java.util.concurrent.*;
import javax.net.ssl.HttpsURLConnection;

public final class MainActivity extends Activity {
    private WebView view;
    private LocalWeb local;
    private FrameLayout root;
    private View video;
    private WebChromeClient.CustomViewCallback fullCallback;
    private final ExecutorService files=Executors.newSingleThreadExecutor();
    private AlertDialog preparing;
    private String download;
    private byte[] sample;
    private ValueCallback<Uri[]> toolPicker;
    volatile String sharedLink="";
    private static final int PICK=101,EXPORT=102,TOOL_PICK=103,SAMPLE=104,ALLOW_UPDATE=105;

    @Override protected void onCreate(Bundle state) {
        super.onCreate(state);
        receiveLink(getIntent());
        root=new FrameLayout(this);
        root.setBackgroundColor(Color.rgb(18,61,54));
        if (Build.VERSION.SDK_INT>=35) {
            root.setOnApplyWindowInsetsListener((v,w)->{
                android.graphics.Insets inset=w.getInsets(WindowInsets.Type.systemBars() |
                    WindowInsets.Type.displayCutout() | WindowInsets.Type.ime());
                v.setPadding(inset.left,inset.top,inset.right,inset.bottom);
                return w;
            });
        }
        setContentView(root);
        view=new WebView(this);
        view.setScrollbarFadingEnabled(true);
        view.setScrollBarDefaultDelayBeforeFade(280);
        view.setScrollBarFadeDuration(120);
        view.setScrollBarSize(Math.round(3*getResources().getDisplayMetrics().density));
        root.addView(view);
        WebSettings settings=view.getSettings();
        settings.setJavaScriptEnabled(true);
        settings.setDomStorageEnabled(true);
        settings.setAllowFileAccess(false);
        settings.setAllowContentAccess(false);
        settings.setMixedContentMode(WebSettings.MIXED_CONTENT_NEVER_ALLOW);
        settings.setCacheMode(WebSettings.LOAD_NO_CACHE);
        settings.setUserAgentString(settings.getUserAgentString()+" MediaFilesManagerAndroid/1");
        view.setWebChromeClient(new WebChromeClient(){
            // Do not stretch WebView's placeholder icon while the actual poster is fetched.
            private final Bitmap blank=Bitmap.createBitmap(1,1,Bitmap.Config.ARGB_8888);
            @Override public Bitmap getDefaultVideoPoster() { return blank; }
            @Override public boolean onShowFileChooser(WebView web,ValueCallback<Uri[]> callback,
                                                        FileChooserParams params) {
                if (toolPicker!=null || local==null || web.getUrl()==null ||
                        !web.getUrl().startsWith(local.origin+"/")) return false;
                Set<String> types=new LinkedHashSet<>();
                for (String accept:params.getAcceptTypes())
                    for (String type:accept.split(","))
                        if (type.trim().matches("(image|audio|video)/([*]|gif|webp|png)")) types.add(type.trim());
                if (types.isEmpty()) return false;
                Intent picker=new Intent(Intent.ACTION_OPEN_DOCUMENT).addCategory(Intent.CATEGORY_OPENABLE)
                    .setType("*/*").putExtra(Intent.EXTRA_MIME_TYPES,types.toArray(new String[0]))
                    .putExtra(Intent.EXTRA_ALLOW_MULTIPLE,params.getMode()==FileChooserParams.MODE_OPEN_MULTIPLE)
                    .putExtra(Intent.EXTRA_LOCAL_ONLY,true);
                try { startActivityForResult(picker,TOOL_PICK); toolPicker=callback; }
                catch (ActivityNotFoundException e) { notifyUser("没有可用的文件选择器"); callback.onReceiveValue(null); }
                return true;
            }
            @Override public void onShowCustomView(View v, CustomViewCallback cb) {
                if (video!=null) { cb.onCustomViewHidden(); return; }
                video=v; fullCallback=cb;
                root.addView(v); view.setVisibility(View.GONE);
            }
            @Override public void onHideCustomView() { exitVideo(); }
        });
        view.setWebViewClient(new WebViewClient(){
            @Override public boolean shouldOverrideUrlLoading(WebView v, WebResourceRequest req) {
                Uri uri=req.getUrl();
                if (local!=null && "http".equals(uri.getScheme()) && local.host.equals(uri.getAuthority())) {
                    if (uri.getPath().startsWith("/download/") ||
                        (uri.getPath().startsWith("/media/") && uri.getQueryParameter("download")!=null)) {
                        export(uri.toString(),null);
                        return true;
                    }
                    return !uri.getPath().matches("/(|phone\\.html|guide\\.html|index\\.html)");
                }
                if (req.hasGesture() && "https".equals(uri.getScheme())) {
                    try { startActivity(new Intent(Intent.ACTION_VIEW,uri)); }
                    catch (ActivityNotFoundException ignored) { notifyUser("没有可打开此链接的浏览器"); }
                }
                return true;
            }
        });
        view.setDownloadListener((url,agent,disposition,mime,size)->export(url,disposition));
        files.execute(()->{
            try {
                ShareFiles.prune(getCacheDir());
                LocalWeb web=new LocalWeb(this);
                runOnUiThread(()->{
                    if (isDestroyed()) { try {web.close();} catch (IOException ignored) {} return; }
                    local=web;
                    CookieManager manager=CookieManager.getInstance();
                    manager.setAcceptCookie(true);
                    manager.setAcceptThirdPartyCookies(view,false);
                    manager.setCookie(web.origin+"/",web.cookie+"; HttpOnly; Path=/; SameSite=Strict",ok->{
                        if (ok && !isDestroyed()) view.loadUrl(web.origin+"/phone.html"+(sharedLink.isEmpty()?"":"#inbox"));
                        else notifyUser("无法启用应用的本地会话");
                    });
                });
            } catch (Exception e) { notifyUser(LocalWeb.message(e)); }
        });
    }
    @Override protected void onNewIntent(Intent intent) {
        super.onNewIntent(intent);
        if (receiveLink(intent)) {
            view.evaluateJavascript("window.phoneShared?.()",null);
            notifyUser("已收到分享链接，可在「本机」核对并获取。");
        }
    }
    private boolean receiveLink(Intent intent) {
        if (intent==null || !Intent.ACTION_SEND.equals(intent.getAction()) ||
                !"text/plain".equals(intent.getType())) return false;
        CharSequence text=intent.getCharSequenceExtra(Intent.EXTRA_TEXT);
        if (text!=null && text.length()<=65536) {
            java.util.regex.Matcher match=java.util.regex.Pattern.compile(
                "(?i)https://[^\\s<>\"，。！？【】（）]+").matcher(text);
            if (match.find() && match.group().length()<=4096) {
                sharedLink=match.group().replaceFirst("[).,;!\\]]+$","");
                return true;
            }
        }
        notifyUser("分享内容里没有完整的 HTTPS 作品链接。");
        return false;
    }
    private void exitVideo() {
        if (video==null) return;
        root.removeView(video); video=null; view.setVisibility(View.VISIBLE);
        fullCallback.onCustomViewHidden();
    }
    private void notifyUser(String text) {
        runOnUiThread(()->Toast.makeText(this,text,Toast.LENGTH_LONG).show());
    }
    void share(long id,int count,Connection.Peer peer) {
        runOnUiThread(()->{
            if (isFinishing() || isDestroyed() || preparing!=null) return;
            AlertDialog dialog=new AlertDialog.Builder(this)
                .setMessage(count>0 ? "正在准备整组 ZIP…" : "正在准备分享…")
                .setNegativeButton("取消",(d,which)->d.cancel()).show();
            preparing=dialog;
            Future<?> task=files.submit(()->{
                try {
                    ShareFiles cache=new ShareFiles(getCacheDir());
                    File result;
                    if (peer==null) result=cache.offline(local.offline.media(id),local.offline.mime(id));
                    else if (count==0) result=cache.single(peer,id);
                    else result=cache.group(peer,()->ShareFiles.members(peer,id,count),index->
                        runOnUiThread(()->{
                            if (dialog.isShowing()) dialog.setMessage("正在打包 "+index+" / "+count);
                        }));
                    runOnUiThread(()->{
                        if (!dialog.isShowing() || isDestroyed() || isFinishing()) { result.delete(); return; }
                        dialog.dismiss();
                        try { startActivity(ShareProvider.chooser(result)); }
                        catch (ActivityNotFoundException | SecurityException e) {
                            result.delete();
                            notifyUser("无法打开系统分享面板");
                        }
                    });
                } catch (Exception e) {
                    runOnUiThread(()->{
                        if (!dialog.isShowing()) return;
                        dialog.dismiss();
                        if (e instanceof ShareFiles.LowSpace) notifyUser("手机空间不足，无法准备分享");
                        else if (peer==null) notifyUser("离线副本不可用，请重新同步");
                        else notifyUser(count>0 ? "未能打包整组，请检查连接和组成员后重试" : "分享失败，请检查连接和媒体是否可用");
                    });
                }
            });
            dialog.setOnCancelListener(d->task.cancel(true));
            dialog.setOnDismissListener(d->preparing=null);
        });
    }
    void requestInstallAccess() {
        runOnUiThread(()->{
            if (isDestroyed()) return;
            try {
                startActivityForResult(new Intent(android.provider.Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES,
                    Uri.parse("package:"+getPackageName())),ALLOW_UPDATE);
            } catch (ActivityNotFoundException | SecurityException e) {
                notifyUser("请在系统设置中允许此应用安装更新，再点下载并更新");
            }
        });
    }
    void select(boolean album) {
        runOnUiThread(()->{
            if (album && Build.VERSION.SDK_INT>=33) {
                Intent picker=new Intent(MediaStore.ACTION_PICK_IMAGES)
                    .putExtra(MediaStore.EXTRA_PICK_IMAGES_MAX,Math.min(500,MediaStore.getPickImagesMaxLimit()))
                    .putExtra(Intent.EXTRA_LOCAL_ONLY,true);
                try { startActivityForResult(picker,PICK); return; }
                catch (ActivityNotFoundException ignored) {}
            }
            Intent picker=new Intent(album?Intent.ACTION_GET_CONTENT:Intent.ACTION_OPEN_DOCUMENT)
                .setType("*/*").addCategory(Intent.CATEGORY_OPENABLE)
                .putExtra(Intent.EXTRA_ALLOW_MULTIPLE,true).putExtra(Intent.EXTRA_LOCAL_ONLY,true)
                .putExtra(Intent.EXTRA_MIME_TYPES,album?new String[]{"image/*","video/*"}:
                        new String[]{"image/*","video/*","audio/*","application/octet-stream"});
            try { startActivityForResult(picker,PICK); }
            catch (ActivityNotFoundException e) { notifyUser("找不到系统选择器，请尝试本机文件"); }
        });
    }
    // WebView cannot pass a blob: URL to the system download manager. These
    // bounded previews stay in memory until the user chooses a destination.
    void saveSample(byte[] bytes,boolean frame) {
        runOnUiThread(()->{
            if (isDestroyed() || sample!=null) return;
            try {
                startActivityForResult(new Intent(Intent.ACTION_CREATE_DOCUMENT)
                    .addCategory(Intent.CATEGORY_OPENABLE).setType(frame?"image/png":"audio/wav")
                    .putExtra(Intent.EXTRA_TITLE,frame?"search-frame.png":"search-audio.wav"),SAMPLE);
                sample=bytes;
            } catch (ActivityNotFoundException e) { notifyUser("没有可用的保存位置"); }
        });
    }
    private void export(String url,String disposition) {
        if (local==null || !url.startsWith(local.origin+"/")) return;
        if (download!=null) { notifyUser("请先选择上一个文件的保存位置"); return; }
        String path=url.substring(local.origin.length());
        if (!path.matches("/(media/[0-9]+|download/[a-f0-9]{32}/[^/]+)(\\?.*)?")) return;
        download=path;
        files.execute(()->{
            try {
                HttpsURLConnection c=local.connection.get().open(path,false);
                String file,type;
                try {
                    c.setRequestMethod("HEAD");
                    if (c.getResponseCode()!=200) throw new IOException("此文件不可下载");
                    type=c.getContentType();
                    String d=c.getHeaderField("Content-Disposition");
                    file=d!=null && d.contains("UTF-8''")?Uri.decode(d.split("UTF-8''",2)[1]):
                        URLUtil.guessFileName(url,disposition,type);
                } finally { c.disconnect(); }
                runOnUiThread(()->{
                    if (isDestroyed()) return;
                    try {
                        startActivityForResult(new Intent(Intent.ACTION_CREATE_DOCUMENT)
                            .addCategory(Intent.CATEGORY_OPENABLE).setType(type).putExtra(Intent.EXTRA_TITLE,file),EXPORT);
                    } catch (ActivityNotFoundException e) { download=null; notifyUser("没有可用的保存位置"); }
                });
            } catch (Exception e) { runOnUiThread(()->download=null); notifyUser(LocalWeb.message(e)); }
        });
    }
    @Override protected void onActivityResult(int request,int result,Intent data) {
        super.onActivityResult(request,result,data);
        if (request==ALLOW_UPDATE) {
            if (view!=null) view.evaluateJavascript("window.phoneInstallAccess?.("+
                getPackageManager().canRequestPackageInstalls()+")",null);
            return;
        }
        if (request==TOOL_PICK && toolPicker!=null) {
            ValueCallback<Uri[]> callback=toolPicker;
            toolPicker=null;
            Set<Uri> selected=new LinkedHashSet<>();
            if (result==RESULT_OK && data!=null) {
                if (data.getClipData()!=null)
                    for (int i=0;i<data.getClipData().getItemCount();i++)
                        selected.add(data.getClipData().getItemAt(i).getUri());
                if (data.getData()!=null) selected.add(data.getData());
            }
            selected.removeIf(uri->uri==null || !"content".equals(uri.getScheme()));
            callback.onReceiveValue(selected.isEmpty()?null:selected.toArray(new Uri[0]));
            return;
        }
        if (request==SAMPLE) {
            byte[] bytes=sample;
            sample=null;
            if (bytes!=null && result==RESULT_OK && data!=null && data.getData()!=null)
                files.execute(()->{
                    try (OutputStream out=getContentResolver().openOutputStream(data.getData())) {
                        out.write(bytes);
                    } catch (Exception e) { notifyUser("未能保存文件"); return; }
                    notifyUser("已保存文件");
                });
            return;
        }
        if (request==EXPORT && download!=null) {
            String path=download;
            download=null;
            if (result!=RESULT_OK || data==null || data.getData()==null) return;
            files.execute(()->{
                try {
                    HttpsURLConnection c=local.connection.get().open(path,false);
                    try {
                        if (c.getResponseCode()!=200) throw new IOException("下载失败");
                        try (InputStream in=c.getInputStream(); OutputStream out=getContentResolver().openOutputStream(data.getData())) {
                            long length=c.getContentLengthLong();
                            LocalWeb.pipe(in,out,length<0 ? Long.MAX_VALUE : length);
                        }
                    } finally { c.disconnect(); }
                    notifyUser("已保存文件");
                } catch (Exception e) { notifyUser(LocalWeb.message(e)); }
            });
        }
        if (request!=PICK || result!=RESULT_OK || data==null) return;
        Set<Uri> uris=new LinkedHashSet<>();
        if (data.getClipData()!=null)
            for (int i=0;i<data.getClipData().getItemCount();i++) uris.add(data.getClipData().getItemAt(i).getUri());
        if (data.getData()!=null) uris.add(data.getData());
        files.execute(()->{
            try {
                String id=local.drafts.stage(new ArrayList<>(uris));
                runOnUiThread(()->{
                    if (!isDestroyed()) view.evaluateJavascript("window.phonePicked?.('"+id+"')",null);
                });
            } catch (Exception e) { notifyUser("未完成暂存，手机原件保留。"+LocalWeb.message(e)); }
        });
    }
    @Override public void onBackPressed() {
        if (video!=null) { exitVideo();return; }
        view.evaluateJavascript("(()=>{if(window.phoneCloseChoices?.())return true;"+
            "const d=[...document.querySelectorAll('dialog[open]')].pop();"+
            "if(d){if(d.dispatchEvent(new Event('cancel',{cancelable:true})))d.close();return true}return false})()",r->{
            if ("true".equals(r)) return;
            if (view.canGoBack()) view.goBack();
            else if (local!=null && view.getUrl()!=null && !view.getUrl().contains("/phone.html")) view.loadUrl(local.origin+"/phone.html#home");
            else moveTaskToBack(true);
        });
    }
    @Override protected void onPause() { view.onPause(); super.onPause(); }
    @Override protected void onResume() { super.onResume();view.onResume(); }
    @Override protected void onDestroy() {
        if (preparing!=null) preparing.cancel();
        if (toolPicker!=null) toolPicker.onReceiveValue(null);
        files.shutdownNow();
        try { if (local!=null) local.close(); } catch (IOException ignored) {}
        root.removeAllViews();view.destroy();super.onDestroy();
    }
}
