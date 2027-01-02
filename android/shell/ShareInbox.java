package org.notesdesk.mobile;

import android.content.*;
import android.content.pm.PackageManager;
import android.database.Cursor;
import android.net.Uri;
import android.provider.OpenableColumns;
import android.webkit.*;
import java.io.*;
import java.util.*;
import org.json.*;

/** Private to one explicit share and one page. Never copy a provider URI into JavaScript. */
final class ShareInbox {
  static final int MAX_FILES = 12;
  private static final long MB = 1024L * 1024;
  private static final String DOCS = "pdf|docx|pptx|txt|md";
  private static final String MEDIA = "mp3|m4a|aac|wav|flac|ogg|opus|mp4|m4v|mov|webm|avi|mpeg|mpg|wmv|3gp";
  private final Context context;
  private final String page;
  private final List<Uri> streams = new ArrayList<>();
  private final String text;
  private final Map<String, Entry> available = new HashMap<>();
  final String id = UUID.randomUUID().toString();

  ShareInbox(Context context, String page, Intent intent) {
    this.context = context.getApplicationContext();
    this.page = page;
    final Set<Uri> input = new LinkedHashSet<>();
    if (Intent.ACTION_SEND_MULTIPLE.equals(intent.getAction())) {
      ArrayList<Uri> list = intent.getParcelableArrayListExtra(Intent.EXTRA_STREAM);
      if (list != null) input.addAll(list);
    } else {
      Uri uri = intent.getParcelableExtra(Intent.EXTRA_STREAM);
      if (uri != null) input.add(uri);
    }
    CharSequence message = intent.getCharSequenceExtra(Intent.EXTRA_TEXT);
    ClipData clips = intent.getClipData();
    if (clips != null && input.isEmpty()) {
      for (int n=0; n<clips.getItemCount(); n++) {
        ClipData.Item item = clips.getItemAt(n);
        Uri uri = item.getUri();
        if (uri != null && "content".equals(uri.getScheme())) input.add(uri);
        else if (message == null && uri != null && "https".equals(uri.getScheme())) message = uri.toString();
        else if (message == null) message = item.getText();
      }
    }
    if (input.size() > MAX_FILES) throw new IllegalArgumentException();
    for (Uri uri : input) {
      if (uri == null || !"content".equals(uri.getScheme()) || uri.getAuthority() == null ||
          context.checkUriPermission(uri, android.os.Process.myPid(), android.os.Process.myUid(),
            Intent.FLAG_GRANT_READ_URI_PERMISSION) != PackageManager.PERMISSION_GRANTED) {
        throw new IllegalArgumentException();
      }
      streams.add(uri);
    }
    text = streams.isEmpty() && message != null ? message.toString() : "";
    if (streams.isEmpty() && (text.trim().isEmpty() || text.length() > 128000)) throw new IllegalArgumentException();
  }

  private static final class Entry {
    final Uri uri;
    final long limit;
    Entry(Uri uri, long limit) { this.uri = uri; this.limit = limit; }
  }

  JSONObject prepare() throws Exception {
    JSONArray files = new JSONArray();
    ContentResolver resolver = context.getContentResolver();
    long budget = 256*MB;
    for (Uri uri : streams) {
      String name = null;
      long size = -1;
      try (Cursor cursor = resolver.query(uri, new String[] {OpenableColumns.DISPLAY_NAME, OpenableColumns.SIZE}, null,null,null)) {
        if (cursor != null && cursor.moveToFirst()) {
          int col = cursor.getColumnIndex(OpenableColumns.DISPLAY_NAME);
          if (col >= 0) name = cursor.getString(col);
          col = cursor.getColumnIndex(OpenableColumns.SIZE);
          if (col >= 0 && !cursor.isNull(col)) size = cursor.getLong(col);
        }
      }
      String mime = resolver.getType(uri);
      if (mime == null) mime = "application/octet-stream";
      if (name == null || name.trim().isEmpty()) name = "공유 자료 " + (files.length()+1);
      name = name.replaceAll("[\\p{Cntrl}/\\\\]", "_").trim();
      if (!name.contains(".")) {
        String ext = MimeTypeMap.getSingleton().getExtensionFromMimeType(mime);
        if (ext != null) name += "." + ext;
      }
      if (name.length() > 240) throw new IOException();
      String lower = name.toLowerCase(Locale.ROOT);
      boolean media = lower.matches(".+\\.("+MEDIA+")");
      if (media ? streams.size() > 1 : !lower.matches(".+\\.("+DOCS+")")) throw new IOException();
      long limit = Math.min(budget, (media ? 256L : 28L)*MB);
      if (size == 0 || size > limit || limit <= 0) throw new IOException();
      budget -= size < 0 ? limit : size;
      String url = page+".nd-inbox/"+id+"/"+UUID.randomUUID();
      synchronized (available) { available.put(url, new Entry(uri, size > 0 ? size : limit)); }
      files.put(new JSONObject().put("name",name).put("url",url).put("mime",mime).put("size",size));
    }
    return new JSONObject().put("page",page).put("id",id).put("text",text).put("files",files);
  }

  WebResourceResponse read(WebResourceRequest request) throws IOException {
    if (request.isForMainFrame() || !"GET".equals(request.getMethod())) throw new IOException();
    Entry entry;
    synchronized (available) { entry = available.remove(request.getUrl().toString()); }
    if (entry == null) throw new IOException();
    InputStream input = context.getContentResolver().openInputStream(entry.uri);
    if (input == null) throw new IOException();
    InputStream bounded = new FilterInputStream(input) {
      long remaining = entry.limit;
      @Override public int read() throws IOException {
        int b = super.read();
        if (b >= 0 && --remaining < 0) throw new IOException();
        return b;
      }
      @Override public int read(byte[] bytes, int off, int len) throws IOException {
        int n = super.read(bytes,off,(int)Math.min(remaining+1,len));
        if (n > 0 && (remaining -= n) < 0) throw new IOException();
        return n;
      }
    };
    Map<String,String> headers = new HashMap<>();
    headers.put("X-Notes-Share",id);
    headers.put("Cache-Control","no-store");
    headers.put("X-Content-Type-Options","nosniff");
    return new WebResourceResponse("application/octet-stream",null,200,"OK",headers,bounded);
  }
}
