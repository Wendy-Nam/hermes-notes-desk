package org.notesdesk.mobile;

import android.app.*;
import android.content.*;
import android.content.pm.PackageManager;
import android.graphics.Color;
import android.net.Uri;
import android.os.*;
import android.view.*;
import android.webkit.*;
import android.widget.*;
import java.io.*;
import java.net.*;
import java.util.*;
import org.json.*;

/** Isolated WebView for the canonical NotesDesk tools. No native JS interface or caller-supplied URLs. */
public class Workspace extends Activity {

  private String HOME, HOST;
  static final Set<String> SECTIONS = Set.of(
    "general",
    "glossary",
    "templates",
    "connections",
    "integrations",
    "tutor",
    "mcp",
    "meetings"
  );
  static final Set<String> ADD = Set.of("audio", "record", "file", "discover", "desk");
  static final Set<String> ITEM = Set.of("reader", "listen", "diagram", "poster");
  private static final String MIC = android.Manifest.permission.RECORD_AUDIO;

  static Intent route(Context context, JSONObject data) throws Exception {
    String HOME = Endpoint.selected(context);
    if (HOME.isEmpty()) throw new IllegalStateException();
    String tool = data.getString("tool"), path;
    if (SECTIONS.contains(tool)) path = "/?nav=settings&section=" + tool;
    else if (ADD.contains(tool)) path = tool.equals("desk") ? "/" : "/?nav=transcript";
    else if (ITEM.contains(tool)) {
      path = Endpoint.detail(HOME, NotesApi.key(data.getString("id")), data.optBoolean("study")).substring(
        HOME.length()
      );
      if (!data.optString("view").isEmpty()) path += "&view=" + NotesApi.key(data.getString("view"));
    } else throw new IllegalArgumentException();
    return new Intent(context, Workspace.class).putExtra("tool", tool).putExtra("url", HOME + path);
  }

  static boolean local(String HOME, String url) {
    try {
      URI u = URI.create(url);
      String p = u.getRawPath();
      return (
        "https".equals(u.getScheme()) &&
        URI.create(HOME).getRawAuthority().equals(u.getRawAuthority()) &&
        p.equals(u.normalize().getRawPath()) &&
        p.startsWith(URI.create(HOME).getRawPath() + "/") &&
        !p.toLowerCase(Locale.ROOT).matches(".*%(2e|2f|5c).*?")
      );
    } catch (Exception ex) {
      return false;
    }
  }

  private boolean local(String url) {
    return local(HOME, url);
  }

  protected boolean page(String url) {
    return local(url) && (URI.create(HOME).getRawPath() + "/").equals(URI.create(url).getRawPath());
  }

  private boolean pdf(String url) {
    return pdf(HOME, url);
  }

  static boolean pdf(String HOME, String url) {
    return (
      local(HOME, url) &&
      URI.create(url)
        .getRawPath()
        .substring(URI.create(HOME).getRawPath().length())
        .matches("/api/exports/[A-Za-z0-9._-]{1,120}/[^/]+\\.pdf")
    );
  }

  // The web-first build reuses this WebView's origin, microphone, picker and PDF rules.
  protected boolean standalone() { return false; }
  protected void noServer() { finish(); }
  protected void deskReady() {}
  protected WebResourceResponse sharedResource(WebResourceRequest request) { return null; }
  protected WebView web;
  private String start, tool;
  private boolean injected, leaving;
  private ProgressBar progress;
  private PermissionRequest mic;
  private ValueCallback<Uri[]> files;
  private boolean multi;
  private String download;

  private int px(int d) {
    return Math.round(d * getResources().getDisplayMetrics().density);
  }

  private Button action(String title, Runnable act) {
    Button b = new Button(this);
    b.setText(title);
    b.setBackgroundColor(Color.WHITE);
    b.setTextColor(0xff17675c);
    b.setTextSize(15);
    b.setMinWidth(0);
    b.setMinimumWidth(0);
    b.setPadding(px(12), 0, px(12), 0);
    b.setOnClickListener(v -> act.run());
    return b;
  }

  protected void say(String s) {
    Toast.makeText(this, s, Toast.LENGTH_LONG).show();
  }

  private void external(String url) {
    try {
      startActivity(new Intent(Intent.ACTION_VIEW, Uri.parse(url)).addCategory(Intent.CATEGORY_BROWSABLE));
    } catch (Exception ignored) {
      say("브라우저를 확인해 주세요.");
    }
  }

  protected void back() {
    if (leaving) return;
    leaving = true;
    if (!page(web.getUrl())) {
      finish();
      return;
    }
    web.evaluateJavascript(
      "(()=>{try{if(typeof liveRecorder!=='undefined'&&(liveRecorder?.isRecording()||liveRecorder?.isDraft()))return true;return !!(typeof state!=='undefined'&&state.editMode)||[...document.querySelectorAll('textarea,input')].some(n=>n.offsetParent&&n.value!==n.defaultValue)}catch(e){return true}})()",
      r -> {
        leaving = false;
        if (isFinishing() || isDestroyed()) return;
        if ("false".equals(r)) finish();
        else new AlertDialog.Builder(this)
          .setTitle("작업을 닫을까요?")
          .setMessage("녹음 중이거나 저장하지 않은 내용은 사라질 수 있어요.")
          .setNegativeButton("계속하기", null)
          .setPositiveButton("닫기", (x, i) -> finish())
          .show();
      }
    );
  }

  @Override
  public void onBackPressed() {
    back();
  }

  private void offerPdf(String url) {
    if (!pdf(url) || download != null) return;
    download = url;
    try {
      startActivityForResult(
        new Intent(Intent.ACTION_CREATE_DOCUMENT)
          .setType("application/pdf")
          .addCategory(Intent.CATEGORY_OPENABLE)
          .putExtra(Intent.EXTRA_TITLE, "NotesDesk.pdf"),
        87
      );
    } catch (Exception x) {
      download = null;
      external(url);
    }
  }

  private void writePdf(String url, Uri dest) {
    if (!pdf(url)) return;
    new Thread(() -> {
      HttpURLConnection c = null;
      boolean ok = false;
      try {
        c = (HttpURLConnection) new URL(url).openConnection(Proxy.NO_PROXY);
        c.setInstanceFollowRedirects(false);
        c.setConnectTimeout(10000);
        c.setReadTimeout(90000);
        c.setUseCaches(false);
        if (c.getResponseCode() != 200) throw new IOException();
        try (DataInputStream in = new DataInputStream(c.getInputStream())) {
          byte[] probe = new byte[5];
          in.readFully(probe);
          if (!Arrays.equals(probe, new byte[] { 37, 80, 68, 70, 45 })) throw new IOException();
          try (OutputStream out = getContentResolver().openOutputStream(dest, "wt")) {
            out.write(probe);
            byte[] buf = new byte[32768];
            int n;
            while ((n = in.read(buf)) != -1) out.write(buf, 0, n);
          }
          ok = true;
        }
      } catch (Exception ignored) {} finally {
        if (c != null) c.disconnect();
      }
      String message = ok ? "PDF를 저장했어요." : "PDF를 저장하지 못했어요. 다시 내보내 주세요.";
      runOnUiThread(() -> say(message));
    }).start();
  }

  private boolean content(Uri uri, int access) {
    return (
      uri != null &&
      "content".equals(uri.getScheme()) &&
      checkUriPermission(uri, android.os.Process.myPid(), android.os.Process.myUid(), access) ==
      PackageManager.PERMISSION_GRANTED
    );
  }

  @Override
  protected void onActivityResult(int code, int result, Intent data) {
    super.onActivityResult(code, result, data);
    boolean ok = result == RESULT_OK && data != null;
    if (code == 87) {
      String url = download;
      download = null;
      if (url != null && ok && content(data.getData(), Intent.FLAG_GRANT_WRITE_URI_PERMISSION)) writePdf(
        url,
        data.getData()
      );
      return;
    }
    if (code != 86 || files == null) return;
    ValueCallback<Uri[]> cb = files;
    files = null;
    ArrayList<Uri> list = new ArrayList<>();
    if (ok && page(web.getUrl())) {
      ClipData clips = data.getClipData();
      if (clips != null && multi) {
        for (int i = 0; i < clips.getItemCount(); i++) list.add(clips.getItemAt(i).getUri());
      } else list.add(data.getData());
    }
    list.removeIf(u -> !content(u, Intent.FLAG_GRANT_READ_URI_PERMISSION));
    cb.onReceiveValue(list.isEmpty() ? null : list.toArray(new Uri[0]));
  }

  private void resolveMic(boolean allow) {
    if (mic == null) return;
    PermissionRequest r = mic;
    mic = null;
    if (
      allow &&
      !isFinishing() &&
      page(web.getUrl()) &&
      checkSelfPermission(MIC) == PackageManager.PERMISSION_GRANTED
    ) r.grant(new String[] { PermissionRequest.RESOURCE_AUDIO_CAPTURE });
    else r.deny();
  }

  @Override
  public void onRequestPermissionsResult(int code, String[] permissions, int[] results) {
    super.onRequestPermissionsResult(code, permissions, results);
    if (code == 85) resolveMic(results.length == 1 && results[0] == PackageManager.PERMISSION_GRANTED);
  }

  @Override
  protected void onDestroy() {
    resolveMic(false);
    if (files != null) files.onReceiveValue(null);
    if (web != null) {
      web.stopLoading();
      web.destroy();
    }
    super.onDestroy();
  }

  private void fallback() {
    if (isFinishing() || isDestroyed()) return;
    progress.setVisibility(View.GONE);
    new AlertDialog.Builder(this)
      .setTitle(standalone() ? "NotesDesk에 연결하지 못했어요" : "도구를 열지 못했어요")
      .setMessage("Tailscale 연결을 확인한 뒤 다시 시도해 주세요.")
      .setNegativeButton("닫기", (d, n) -> finish())
      .setPositiveButton("다시 시도", (d, n) -> {
        injected = false;
        web.loadUrl(start);
      })
      .setNeutralButton(standalone() ? "서버 주소" : "웹에서 열기", (d, n) -> {
        if (standalone()) noServer(); else external(start);
      })
      .show();
  }

  private void enter(WebView v, String url) {
    if (injected || !page(url)) return;
    injected = true;
    String command =
      switch (tool) {
        case "audio", "record", "file" -> "openIngestModal('" + tool + "')";
        case "discover" -> "openDiscover()";
        case "diagram" -> "openDiagramPicker()";
        case "poster" -> "openImagePicker('')";
        default -> "";
      };
    String prep =
      "(()=>{const css=document.createElement('style');css.textContent='@media(max-width:600px){.settings-pane{--settings-gutter:16px}.settings-nav button{min-height:44px;overflow-wrap:anywhere}.settings-nav{grid-template-columns:repeat(5,minmax(0,1fr))}.settings-task,.settings-subcard-row,.settings-row{min-width:0;overflow-wrap:anywhere}.settings-task-actions{flex-wrap:wrap}.reader-card{overflow-wrap:anywhere}.settings-pane input,.settings-pane textarea,.ingest-form input{max-width:100%;font-size:16px}.settings-nav,.viewbar{max-width:100vw}}';document.head.append(css);";
    if (!command.isEmpty()) {
      boolean requiresItem = ITEM.contains(tool);
      String check = requiresItem
        ? "state.detail&&state.currentId===new URL(location.href).searchParams.get('id')&&state.activeView===new URL(location.href).searchParams.get('view')"
        : "true";
      prep +=
        "let n=0;function enter(){try{if(" +
        check +
        "){" +
        command +
        ";return}}catch{}if(++n<120)setTimeout(enter,250);else if(typeof toast==='function')toast('도구를 열지 못했어요. 자료와 요약을 다시 확인하세요.')}enter();";
    }
    v.evaluateJavascript(prep + "})()", null);
  }

  @Override
  protected void onCreate(Bundle saved) {
    super.onCreate(saved);
    HOME = Endpoint.selected(this);
    if (HOME.isEmpty()) {
      noServer();
      return;
    }
    HOST = URI.create(HOME).getHost();
    start = standalone() ? HOME + "/" : getIntent().getStringExtra("url");
    tool = standalone() ? "desk" : getIntent().getStringExtra("tool");
    if (!page(start) || tool == null) {
      finish();
      return;
    }
    getWindow().setDecorFitsSystemWindows(false);
    LinearLayout root = new LinearLayout(this);
    root.setOrientation(LinearLayout.VERTICAL);
    root.setBackgroundColor(Color.WHITE);
    root.setOnApplyWindowInsetsListener((v, i) -> {
      android.graphics.Insets a = i.getInsets(
        WindowInsets.Type.systemBars() | WindowInsets.Type.displayCutout() | WindowInsets.Type.ime()
      );
      v.setPadding(a.left, a.top, a.right, a.bottom);
      return WindowInsets.CONSUMED;
    });
    LinearLayout bar = new LinearLayout(this);
    bar.addView(action("‹  돌아가기", this::back), new LinearLayout.LayoutParams(-2, -1));
    bar.addView(new View(this), new LinearLayout.LayoutParams(0, -1, 1));
    bar.addView(action("웹에서 열기 ↗", () -> external(start)), new LinearLayout.LayoutParams(-2, -1));
    if (!standalone()) root.addView(bar, -1, px(48));
    progress = new ProgressBar(this, null, android.R.attr.progressBarStyleHorizontal);
    if (!standalone()) root.addView(progress, -1, px(3));
    web = new WebView(this);
    root.addView(web, new LinearLayout.LayoutParams(-1, 0, 1));
    setContentView(root);
    WebSettings s = web.getSettings();
    if (standalone()) s.setUserAgentString(s.getUserAgentString() + " NotesDeskShell/1");
    s.setJavaScriptEnabled(true);
    s.setDomStorageEnabled(true);
    s.setAllowFileAccess(false);
    s.setAllowContentAccess(false);
    s.setMixedContentMode(WebSettings.MIXED_CONTENT_NEVER_ALLOW);
    s.setGeolocationEnabled(false);
    s.setCacheMode(WebSettings.LOAD_NO_CACHE);
    s.setJavaScriptCanOpenWindowsAutomatically(false);
    web.setImportantForAutofill(View.IMPORTANT_FOR_AUTOFILL_NO_EXCLUDE_DESCENDANTS);
    web.setDownloadListener((url, agent, disposition, type, len) -> {
      if (pdf(url)) offerPdf(url);
      else say("이 형식은 웹에서 저장해 주세요.");
    });
    web.setWebViewClient(
      new WebViewClient() {
        @Override
        public WebResourceResponse shouldInterceptRequest(WebView view, WebResourceRequest request) {
          return sharedResource(request);
        }

        @Override
        public boolean shouldOverrideUrlLoading(WebView v, WebResourceRequest r) {
          String url = r.getUrl().toString();
          if (!r.isForMainFrame()) return !local(url);
          if (page(url)) return false;
          if (pdf(url)) offerPdf(url);
          else if (r.hasGesture() && "https".equals(r.getUrl().getScheme())) external(url);
          return true;
        }

        @Override
        public void onReceivedError(WebView v, WebResourceRequest r, WebResourceError x) {
          if (r.isForMainFrame()) fallback();
        }

        @Override
        public void onReceivedHttpError(WebView v, WebResourceRequest r, WebResourceResponse x) {
          if (r.isForMainFrame()) fallback();
        }

        @Override
        public void onPageFinished(WebView v, String url) {
          if (standalone()) {
            if (page(url)) deskReady();
          } else enter(v, url);
        }
      }
    );
    web.setWebChromeClient(
      new WebChromeClient() {
        @Override
        public boolean onConsoleMessage(ConsoleMessage m) {
          return true;
        }

        @Override
        public void onProgressChanged(WebView v, int n) {
          progress.setVisibility(n < 100 ? View.VISIBLE : View.GONE);
          progress.setProgress(n);
        }

        @Override
        public void onPermissionRequestCanceled(PermissionRequest r) {
          if (mic == r) mic = null;
        }

        @Override
        public void onPermissionRequest(PermissionRequest r) {
          Uri origin = r.getOrigin();
          if (
            mic != null ||
            !hasWindowFocus() ||
            !page(web.getUrl()) ||
            !"https".equals(origin.getScheme()) ||
            !HOST.equals(origin.getEncodedAuthority()) ||
            !Arrays.equals(r.getResources(), new String[] { PermissionRequest.RESOURCE_AUDIO_CAPTURE })
          ) {
            r.deny();
            return;
          }
          mic = r;
          new AlertDialog.Builder(Workspace.this)
            .setTitle("녹음에 마이크를 사용할까요?")
            .setMessage(
              "실시간 자막을 켜면 음성이 NotesDesk 서버로 전송돼요. 녹음이 끝날 때까지 이 화면을 열어 두세요."
            )
            .setOnCancelListener(d -> {
              if (mic == r) resolveMic(false);
            })
            .setNegativeButton("취소", (d, i) -> {
              if (mic == r) resolveMic(false);
            })
            .setPositiveButton("이번 녹음 허용", (d, i) -> {
              if (mic != r) return;
              if (checkSelfPermission(MIC) == PackageManager.PERMISSION_GRANTED) resolveMic(true);
              else requestPermissions(new String[] { MIC }, 85);
            })
            .show();
        }

        @Override
        public boolean onShowFileChooser(WebView v, ValueCallback<Uri[]> result, FileChooserParams params) {
          if (!page(v.getUrl()) || files != null) {
            result.onReceiveValue(null);
            return true;
          }
          files = result;
          multi = params.getMode() == FileChooserParams.MODE_OPEN_MULTIPLE;
          Intent picker = new Intent(Intent.ACTION_OPEN_DOCUMENT)
            .addCategory(Intent.CATEGORY_OPENABLE)
            .setType(tool.equals("audio") ? "audio/*" : "*/*")
            .putExtra(Intent.EXTRA_ALLOW_MULTIPLE, multi);
          try {
            startActivityForResult(picker, 86);
          } catch (Exception ex) {
            files = null;
            result.onReceiveValue(null);
          }
          return true;
        }
      }
    );
    if (Build.VERSION.SDK_INT >= 33) getOnBackInvokedDispatcher()
      .registerOnBackInvokedCallback(android.window.OnBackInvokedDispatcher.PRIORITY_DEFAULT, this::back);
    web.loadUrl(start);
  }
}
