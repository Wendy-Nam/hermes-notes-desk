package org.notesdesk.mobile;

import java.net.*;
import java.util.*;
import org.json.*;

/** The only remote is the personal NotesDesk root, never a URL from the WebView. */
final class Client {

  static JSONObject request(String server, String op, JSONObject d) throws Exception {
    if (NotesApi.OPS.contains(op)) return NotesApi.call(server, op, d);
    return run(op, d, (method, path, payload) -> NotesApi.send(server, method, path, payload));
  }

  static JSONObject run(String op, JSONObject d, NotesApi.Transport send) throws Exception {
    if (Study.OPS.contains(op)) return Study.run(op, d, send);
    switch (op) {
      case "items": {
        String q = NotesApi.text(d, "q", 120, true).trim();
        return send.send("GET", "items" + (q.isEmpty() ? "" : "?q=" + URLEncoder.encode(q, "UTF-8")), null);
      }
      case "annotations":
        return send.send("GET", "items/" + NotesApi.key(d.getString("id")) + "/annotations", null);
      case "item": {
        String id = NotesApi.key(d.getString("id"));
        JSONObject r = send.send("GET", "items/" + id, null);
        if (r.has("error")) return r;
        if (!id.equals(r.getJSONObject("meta").getString("id"))) return NotesApi.problem("conflict");
        JSONObject views = r.getJSONObject("views"), old = r.optJSONObject("views_before_transcript_repair");
        for (Iterator<String> it = views.keys(); it.hasNext();) {
          String k = it.next();
          if (
            !(views.get(k) instanceof String) ||
            (old != null && old.has(k)) ||
            NotesApi.has(r.optJSONArray("views_before_transcript_repair"), k)
          ) it.remove();
        }
        if (r.optString("refined_text", "").isEmpty()) r.put("refined_text", r.optString("raw_text", ""));
        JSONObject out = new JSONObject();
        for (String k : List.of(
          "meta",
          "refined_text",
          "views",
          "deletable_views",
          "qas",
          "has_audio",
          "exports",
          "diagrams",
          "images"
        )) out.put(k, r.opt(k));
        return out;
      }
      case "link": {
        String s = NotesApi.text(d, "url", 2048, false).trim();
        URI u = URI.create(s);
        String h = (u.getHost() == null ? "" : u.getHost()).toLowerCase(Locale.ROOT);
        if (
          !"https".equalsIgnoreCase(u.getScheme()) ||
          !h.matches("[a-z0-9.-]+\\.[a-z]{2,24}") ||
          h.matches(".*\\.(local|internal|lan|localhost|ts\\.net)") ||
          u.getUserInfo() != null ||
          (u.getPort() != -1 && u.getPort() != 443)
        ) return NotesApi.problem("invalid");
        boolean youtube = Set.of("youtube.com", "www.youtube.com", "m.youtube.com", "music.youtube.com",
          "youtube-nocookie.com", "www.youtube-nocookie.com", "youtu.be").contains(h);
        // Never infer a paid analysis from a URL received via Android Share.
        boolean analyze = youtube && Boolean.TRUE.equals(d.opt("analyze_video"));
        return send.send("POST", "ingest/url", new JSONObject().put("url", s)
          .put("generate_notes", false).put("analyze_video", analyze));
      }
      default:
        throw new SecurityException();
    }
  }

  static JSONObject upload(String name, byte[] bytes, NotesApi.Transport send) throws Exception {
    if (
      bytes.length < 5 ||
      bytes.length > 8388608 ||
      bytes[0] != '%' ||
      bytes[1] != 'P' ||
      bytes[2] != 'D' ||
      bytes[3] != 'F' ||
      bytes[4] != '-'
    ) return NotesApi.problem("pdf");
    String b64 = android.util.Base64.encodeToString(bytes, android.util.Base64.NO_WRAP);
    return send.send(
      "POST",
      "ingest/upload",
      new JSONObject().put("filename", name).put("content_b64", b64).put("generate_notes", false)
    );
  }
}
