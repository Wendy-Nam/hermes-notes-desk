package org.notesdesk.mobile;

import android.app.*;
import android.content.*;
import android.content.pm.PackageManager;
import android.database.Cursor;
import android.net.Uri;
import android.os.*;
import android.provider.OpenableColumns;
import android.view.*;
import android.webkit.*;
import android.widget.*;
import java.io.*;
import java.util.*;
import java.util.concurrent.*;
import org.json.*;

public final class NotesActivity extends Activity {

  static final String ORIGIN = "https://appassets.androidplatform.net/";
  static final Set<String> ASSETS = Set.of(
    "index.html",
    "study.css",
    "study.js",
    "notes-mobile.css",
    "notes-mobile.js",
    "app.js",
    "app.css",
    "assets/pretendard.woff2"
  );
  final ExecutorService worker = Executors.newFixedThreadPool(3);
  private WebView web;
  private boolean ready;
  private Intent inbound;
  private Uri chosen;
  private String token = "", name = "";
  private int pending;
  private boolean sending, changing;
  private String server;

  @Override
  protected void onCreate(Bundle saved) {
    super.onCreate(saved);
    server = Endpoint.selected(this);
    getWindow().setDecorFitsSystemWindows(false);
    FrameLayout root = new FrameLayout(this);
    root.setOnApplyWindowInsetsListener((v, i) -> {
      android.graphics.Insets s = i.getInsets(
        WindowInsets.Type.systemBars() | WindowInsets.Type.displayCutout() | WindowInsets.Type.ime()
      );
      v.setPadding(s.left, s.top, s.right, s.bottom);
      return WindowInsets.CONSUMED;
    });
    web = new WebView(this);
    root.addView(web, new FrameLayout.LayoutParams(-1, -1));
    setContentView(root);
    WebSettings s = web.getSettings();
    s.setJavaScriptEnabled(true);
    s.setDomStorageEnabled(false);
    s.setAllowFileAccess(false);
    s.setAllowContentAccess(false);
    s.setGeolocationEnabled(false);
    s.setMixedContentMode(WebSettings.MIXED_CONTENT_NEVER_ALLOW);
    s.setCacheMode(WebSettings.LOAD_NO_CACHE);
    CookieManager.getInstance().setAcceptCookie(false);
    web.setImportantForAutofill(View.IMPORTANT_FOR_AUTOFILL_NO_EXCLUDE_DESCENDANTS);
    web.addJavascriptInterface(new Api(), "DeskNative");
    web.setWebViewClient(
      new WebViewClient() {
        @Override
        public boolean shouldOverrideUrlLoading(WebView w, WebResourceRequest r) {
          return true;
        }

        @Override
        public WebResourceResponse shouldInterceptRequest(WebView v, WebResourceRequest req) {
          try {
            String full = req.getUrl().toString();
            if (!req.getMethod().equals("GET") || !full.startsWith(ORIGIN)) throw new IOException();
            String file = full.substring(ORIGIN.length());
            if (
              !ASSETS.contains(file) || (req.isForMainFrame() && !file.equals("index.html"))
            ) throw new IOException();
            String mime = file.endsWith(".js")
              ? "text/javascript"
              : file.endsWith(".css") ? "text/css" : file.endsWith(".woff2") ? "font/woff2" : "text/html";
            return new WebResourceResponse(
              mime,
              mime.startsWith("text/") ? "UTF-8" : null,
              200,
              "OK",
              Map.of("Cache-Control", "no-store", "X-Content-Type-Options", "nosniff"),
              getAssets().open(file)
            );
          } catch (IOException blocked) {
            return new WebResourceResponse(
              "text/plain",
              "UTF-8",
              403,
              "Blocked",
              Map.of(),
              new ByteArrayInputStream(new byte[0])
            );
          }
        }
      }
    );
    if (Build.VERSION.SDK_INT >= 33) getOnBackInvokedDispatcher()
      .registerOnBackInvokedCallback(android.window.OnBackInvokedDispatcher.PRIORITY_DEFAULT, this::back);
    inbound = getIntent();
    web.loadUrl(ORIGIN + "index.html");
  }

  void back() {
    if (!ready) {
      finish();
      return;
    }
    web.evaluateJavascript("Desk.back()", r -> {
      if (!"true".equals(r)) moveTaskToBack(true);
    });
  }

  @Override
  public void onBackPressed() {
    back();
  }

  @Override
  protected void onDestroy() {
    ready = false;
    worker.shutdownNow();
    if (web != null) {
      web.removeJavascriptInterface("DeskNative");
      web.destroy();
    }
    super.onDestroy();
  }

  @Override
  protected void onNewIntent(Intent i) {
    super.onNewIntent(i);
    inbound = i;
    deliver();
  }

  private void finishRequest(int id, JSONObject r) {
    String value = JSONObject.quote(r.toString()).replace("\u2028", "\\u2028").replace("\u2029", "\\u2029");
    runOnUiThread(() -> {
      if (ready && !isDestroyed()) web.evaluateJavascript(
        "Desk.receive(" + id + ",JSON.parse(" + value + "))",
        null
      );
    });
  }

  private void fail(int id, String why) {
    try {
      finishRequest(id, NotesApi.problem(why));
    } catch (JSONException ignored) {}
  }

  private final class Api {

    @JavascriptInterface
    public String origin() {
      return server;
    }

    @JavascriptInterface
    public void ready() {
      runOnUiThread(() -> {
        if (!isDestroyed() && (ORIGIN + "index.html").equals(web.getUrl())) {
          ready = true;
          deliver();
        }
      });
    }

    @JavascriptInterface
    public void request(int id, String op, String body) {
      runOnUiThread(() -> {
        if (!ready || isDestroyed()) return;
        try {
          JSONObject d = new JSONObject(body);
          if (changing) {
            fail(id, "busy");
            return;
          }
          if ("connect".equals(op)) {
            if (sending || !d.optBoolean("confirmed")) {
              fail(id, "busy");
              return;
            }
            String input = d.getString("server"), target;
            try {
              target = Endpoint.root(input);
            } catch (IllegalArgumentException invalid) {
              fail(id, "address");
              return;
            }
            final String dest = target;
            changing = true;
            worker.execute(() -> {
              JSONObject result;
              try {
                result = Endpoint.check(dest, (method, path, payload) ->
                  NotesApi.send(dest, method, path, payload)
                );
              } catch (Exception x) {
                runOnUiThread(() -> {
                  changing = false;
                  fail(id, "offline");
                });
                return;
              }
              runOnUiThread(() -> {
                if (!ready || isDestroyed() || isFinishing()) return;
                if (!result.optBoolean("ok")) {
                  changing = false;
                  finishRequest(id, result);
                  return;
                }
                if (!Endpoint.prefs(NotesActivity.this).edit().putString("root", dest).commit()) {
                  changing = false;
                  fail(id, "storage");
                  return;
                }
                if (dest.equals(server)) {
                  changing = false;
                  finishRequest(id, result);
                  return;
                }
                // Never carry a document, shared file, pending job, or JS request into a different account.
                ready = false;
                inbound = null;
                setIntent(new Intent());
                recreate();
              });
            });
            return;
          }
          if (server.isEmpty()) {
            fail(id, "unpaired");
            return;
          }
          if ("workspace".equals(op)) {
            startActivityForResult(Workspace.route(NotesActivity.this, d), 77);
            finishRequest(id, new JSONObject());
            return;
          }
          if ("exportFile".equals(op)) {
            String file = NotesApi.text(d, "filename", 240, false);
            if (
              file.contains("/") || file.contains("\\") || !file.endsWith(".pdf")
            ) throw new IllegalArgumentException();
            String url = server + "/api/exports/" + NotesApi.key(d.getString("id")) + "/" + Uri.encode(file);
            if (!Workspace.pdf(server, url)) throw new IllegalArgumentException();
            startActivity(
              new Intent(Intent.ACTION_VIEW, Uri.parse(url)).addCategory(Intent.CATEGORY_BROWSABLE)
            );
            finishRequest(id, new JSONObject());
            return;
          }
          if ("pick".equals(op)) {
            pending = id;
            startActivityForResult(
              new Intent(Intent.ACTION_OPEN_DOCUMENT)
                .addCategory(Intent.CATEGORY_OPENABLE)
                .setType("application/pdf"),
              73
            );
            return;
          }
          if ("openDeskItem".equals(op)) {
            startActivity(
              new Intent(
                Intent.ACTION_VIEW,
                Uri.parse(Endpoint.detail(server, d.getString("id"), d.optBoolean("study")))
              ).addCategory(Intent.CATEGORY_BROWSABLE)
            );
            finishRequest(id, new JSONObject());
            return;
          }
          boolean add = "upload".equals(op) || "link".equals(op);
          if (add && sending) {
            fail(id, "busy");
            return;
          }
          Uri file = chosen;
          String label = name;
          if ("upload".equals(op) && (file == null || !token.equals(d.getString("token")))) {
            fail(id, "pdf");
            return;
          }
          if (add) sending = true;
          worker.execute(() -> {
            try {
              JSONObject r = "upload".equals(op) ? post(file, label) : Client.request(server, op, d);
              finishRequest(id, r);
            } catch (Exception x) {
              fail(id, "upload".equals(op) ? "pdf" : "invalid");
            } finally {
              if (add) runOnUiThread(() -> sending = false);
            }
          });
        } catch (Exception ex) {
          fail(id, "invalid");
        }
      });
    }
  }

  private JSONObject post(Uri u, String label) throws Exception {
    try (
      InputStream in = getContentResolver().openInputStream(u);
      ByteArrayOutputStream out = new ByteArrayOutputStream()
    ) {
      byte[] buf = new byte[32768];
      int n;
      while ((n = in.read(buf)) != -1) {
        if (out.size() + n > 8388608) return NotesApi.problem("pdf");
        out.write(buf, 0, n);
      }
      return Client.upload(label, out.toByteArray(), (method, path, payload) ->
        NotesApi.send(server, method, path, payload)
      );
    }
  }

  private void offer(int id, Uri u) {
    if (
      u == null ||
      !"content".equals(u.getScheme()) ||
      checkUriPermission(
        u,
        android.os.Process.myPid(),
        android.os.Process.myUid(),
        Intent.FLAG_GRANT_READ_URI_PERMISSION
      ) !=
      PackageManager.PERMISSION_GRANTED
    ) {
      fail(id, "pdf");
      return;
    }
    String nonce = UUID.randomUUID().toString();
    chosen = u;
    token = nonce;
    name = "자료.pdf";
    worker.execute(() -> {
      String found = "자료.pdf";
      try (
        Cursor cur = getContentResolver()
          .query(u, new String[] { OpenableColumns.DISPLAY_NAME }, null, null, null)
      ) {
        if (cur != null && cur.moveToFirst()) {
          String n = cur.getString(0);
          if (n != null && n.matches("(?i)[a-z0-9_가-힣 .()-]{1,120}\\.pdf")) found = n;
        }
      } catch (Exception ignored) {}
      final String title = found;
      runOnUiThread(() -> {
        try {
          if (!nonce.equals(token)) {
            fail(id, "cancel");
            return;
          }
          name = title;
          finishRequest(id, new JSONObject().put("token", nonce).put("name", title));
        } catch (Exception ex) {
          fail(id, "pdf");
        }
      });
    });
  }

  @Override
  protected void onActivityResult(int request, int result, Intent data) {
    super.onActivityResult(request, result, data);
    if (request == 77) {
      if (ready) web.evaluateJavascript("Desk.returned()", null);
      return;
    }
    if (request != 73) return;
    int id = pending;
    pending = 0;
    if (result == RESULT_OK && data != null) offer(id, data.getData());
    else fail(id, "cancel");
  }

  void deliver() {
    if (!ready || inbound == null) return;
    Intent i = inbound;
    inbound = null;
    setIntent(new Intent());
    if (Intent.ACTION_VIEW.equals(i.getAction())) {
      try {
        Uri u = i.getData();
        if (u != null && "notesdesk".equals(u.getScheme()) && "connect".equals(u.getEncodedAuthority())) {
          String target = Endpoint.root(u.getQueryParameter("server"));
          finishRequest(-3, new JSONObject().put("server", target));
          return;
        }
        if (u != null && !server.isEmpty() && u.toString().startsWith(server + "/")) {
          String id = u.getQueryParameter("id");
          finishRequest(-2, new JSONObject().put("id", id == null ? "" : NotesApi.key(id)));
        }
      } catch (Exception ignored) {
        fail(-3, "address");
      }
      return;
    }
    if (server.isEmpty()) return;
    if (!Intent.ACTION_SEND.equals(i.getAction())) return;
    try {
      if ("application/pdf".equals(i.getType())) {
        Object stream = i.getParcelableExtra(Intent.EXTRA_STREAM);
        if (stream instanceof Uri u) offer(-1, u);
        else fail(-1, "pdf");
      } else if ("text/plain".equals(i.getType())) {
        String t = i.getStringExtra(Intent.EXTRA_TEXT);
        if (t == null || t.length() > 5000) throw new IllegalArgumentException();
        finishRequest(-1, new JSONObject().put("text", t));
      }
    } catch (Exception e) {
      fail(-1, "invalid");
    }
  }
}
