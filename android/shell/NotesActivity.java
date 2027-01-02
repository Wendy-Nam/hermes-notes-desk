package org.notesdesk.mobile;

import android.app.*;
import android.content.*;
import android.os.Bundle;
import android.webkit.*;
import android.widget.*;
import java.io.*;
import java.nio.charset.StandardCharsets;
import java.util.*;
import org.json.*;

/** Trial launcher. The selected HTTPS page is the UI. No native JS bridge. */
public final class NotesActivity extends Workspace {
  private final ArrayDeque<ShareInbox> queue = new ArrayDeque<>();
  private volatile ShareInbox transfer;
  private boolean loaded, leaving, paused;
  private String page, script, backScript;
  private Button waiting;
  private long until;

  @Override protected boolean standalone() { return true; }

  private String asset(String name) {
    try (BufferedReader reader = new BufferedReader(new InputStreamReader(getAssets().open(name),StandardCharsets.UTF_8))) {
      StringBuilder content = new StringBuilder();
      for (String line; (line = reader.readLine()) != null;) content.append(line).append('\n');
      return content.toString();
    } catch (IOException ex) { throw new IllegalStateException(ex); }
  }

  @Override protected void onCreate(Bundle state) {
    super.onCreate(state);
    if (web == null) return;
    page = Endpoint.selected(this) + "/";
    script = asset("share.js");
    backScript = asset("back.js");
    waiting = new Button(this);
    waiting.setTextColor(0xff232421);
    waiting.setBackgroundColor(0xfff1f3ef);
    waiting.setTextSize(14);
    waiting.setVisibility(android.view.View.GONE);
    waiting.setOnClickListener(v -> { paused = false; deliver(); });
    waiting.setOnLongClickListener(v -> {
      if (paused && !queue.isEmpty()) {
        new AlertDialog.Builder(this).setMessage("대기 중인 첫 번째 공유를 취소할까요?")
          .setNegativeButton("계속하기", null).setPositiveButton("취소하기",(d,i) -> {
            if (paused) { queue.poll(); paused = false; deliver(); }
          }).show();
      }
      return true;
    });
    ((LinearLayout)web.getParent()).addView(waiting,0);
    if (state == null) receive(getIntent());
  }

  @Override protected void noServer() {
    EditText address = new EditText(this);
    address.setSingleLine(true);
    address.setHint("https://example.org/notes");
    address.setText(Endpoint.selected(this));
    address.setInputType(android.text.InputType.TYPE_CLASS_TEXT | android.text.InputType.TYPE_TEXT_VARIATION_URI);
    AlertDialog dialog = new AlertDialog.Builder(this).setTitle("NotesDesk 서버 주소")
      .setView(address).setPositiveButton("연결",null).setNegativeButton("취소",(d,i)->finish())
      .setOnCancelListener(d->finish()).show();
    Button connect = dialog.getButton(AlertDialog.BUTTON_POSITIVE);
    connect.setOnClickListener(v -> {
      final String dest;
      try { dest = Endpoint.root(address.getText().toString()); }
      catch (Exception ex) { address.setError("HTTPS 기본 주소를 확인해 주세요."); return; }
      connect.setEnabled(false);
      new Thread(() -> {
        try {
          JSONObject ok = Endpoint.check(dest,(method,path,body) -> NotesApi.send(dest,method,path,body));
          if (!ok.optBoolean("ok")) throw new IOException();
          runOnUiThread(() -> {
            if (!dialog.isShowing() || isFinishing() || isDestroyed()) return;
            Endpoint.prefs(this).edit().putString("root",dest).apply();
            dialog.dismiss();
            // Never forward pending shared content across an account change.
            if (web != null) { setIntent(new Intent()); queue.clear(); }
            recreate();
          });
        } catch (Exception ex) {
          runOnUiThread(() -> { connect.setEnabled(true); address.setError("주소와 서버 연결을 확인해 주세요."); });
        }
      }).start();
    });
  }

  @Override protected void onNewIntent(Intent incoming) {
    super.onNewIntent(incoming);
    if (web != null) receive(incoming);
    else setIntent(incoming);
  }

  private void receive(Intent intent) {
    if (intent == null || (!Intent.ACTION_SEND.equals(intent.getAction()) && !Intent.ACTION_SEND_MULTIPLE.equals(intent.getAction()))) return;
    setIntent(new Intent());
    try {
      if (queue.size() >= 6) { say("대기 중인 공유를 먼저 처리해 주세요."); return; }
      queue.add(new ShareInbox(this,page,intent));
      deliver();
    } catch (RuntimeException error) { say("공유한 자료를 읽을 수 없어요. 원본 앱에서 다시 공유해 주세요."); }
  }

  @Override protected void deskReady() {
    loaded = true;
    deliver();
  }

  private void deliver() {
    if (!loaded || transfer != null || isFinishing() || isDestroyed() || waiting == null) return;
    ShareInbox next = queue.peek();
    waiting.setVisibility(next == null ? android.view.View.GONE : android.view.View.VISIBLE);
    if (next == null) return;
    if (paused || !page(web.getUrl())) {
      paused = true;
      waiting.setText("공유 대기 " + queue.size() + "건 · 눌러서 추가");
      return;
    }
    waiting.setText("공유한 자료를 확인하는 중…");
    transfer = next;
    new Thread(() -> {
      try {
        String packet = next.prepare().toString();
        runOnUiThread(() -> {
          if (transfer != next || isDestroyed()) return;
          until = android.os.SystemClock.elapsedRealtime() + 120000;
          evaluate(next,script+"("+packet+")");
        });
      } catch (Exception ex) { runOnUiThread(() -> finishShare(next,"error")); }
    }).start();
  }

  private void evaluate(ShareInbox next, String code) {
    if (transfer != next || isDestroyed() || isFinishing()) return;
    if (!page(web.getUrl()) || android.os.SystemClock.elapsedRealtime() > until) { finishShare(next,"error"); return; }
    web.evaluateJavascript(code, raw -> {
      if (transfer != next || isDestroyed()) return;
      String result = raw == null ? "" : raw.replace("\"", "");
      if (result.equals("loading") || result.equals("wait")) {
        String again = result.equals("wait") ? code :
          "window.ndSharedDraft?.id === '" + next.id + "' ? window.ndSharedDraft.status : 'error'";
        web.postDelayed(() -> evaluate(next,again),200);
      } else finishShare(next,result);
    });
  }

  private void finishShare(ShareInbox next,String result) {
    if (transfer != next || isDestroyed()) return;
    transfer = null;
    paused = result.equals("busy");
    if (!paused) queue.poll();
    if (!paused && !result.equals("done")) say("자료를 열지 못했어요. 파일 형식·크기와 읽기 권한을 확인해 주세요.");
    if (paused) say("기존 작업을 마친 뒤 위의 공유 대기를 눌러 주세요.");
    deliver();
  }

  @Override protected WebResourceResponse sharedResource(WebResourceRequest request) {
    if (!request.getUrl().toString().startsWith(page+".nd-inbox/")) return null;
    ShareInbox next = transfer;
    try { if (next != null) return next.read(request); } catch (Exception ignored) {}
    return new WebResourceResponse("text/plain","utf-8",404,"Not Found",Collections.emptyMap(),new ByteArrayInputStream(new byte[0]));
  }

  @Override protected void back() {
    if (leaving) return;
    if (web == null || !page(web.getUrl())) { finish(); return; }
    leaving = true;
    web.evaluateJavascript(backScript+"("+JSONObject.quote(page)+")",result -> {
      leaving = false;
      if (isFinishing() || isDestroyed() || "\"handled\"".equals(result)) return;
      if ("\"exit\"".equals(result) && queue.isEmpty()) moveTaskToBack(true);
      else new AlertDialog.Builder(this).setTitle("작업을 닫을까요?")
        .setMessage("저장하지 않은 내용이나 대기 중인 공유가 사라질 수 있어요.")
        .setNegativeButton("계속하기",null).setPositiveButton("닫기",(d,i) -> finish()).show();
    });
  }

  @Override protected void onDestroy() {
    transfer = null;
    queue.clear();
    super.onDestroy();
  }
}
