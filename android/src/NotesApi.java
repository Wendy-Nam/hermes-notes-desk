package org.notesdesk.mobile;

import java.io.*;
import java.net.*;
import java.nio.charset.StandardCharsets;
import java.util.*;
import java.util.concurrent.ConcurrentHashMap;
import org.json.*;

/** Typed NotesDesk operations. No generic proxy, original deletion, or third-party writes. */
final class NotesApi {

  static final Set<String> OPS = Set.of(
    "templates",
    "job",
    "ask",
    "pin",
    "generate",
    "memo",
    "underline",
    "editMemo",
    "deleteMemo",
    "deleteView",
    "saveBody",
    "propose",
    "applyProposal",
    "undoProposal",
    "pdfExport"
  );
  private static final Set<String> busy = ConcurrentHashMap.newKeySet();
  private static final Set<String> PROTECTED = Set.of(
    "raw",
    "refined",
    "legacy_summary",
    "original",
    "__proto__",
    "constructor",
    "prototype"
  );

  static boolean enabled(String mode, String server) {
    try {
      return "tail".equals(mode) && Endpoint.root(server).equals(server);
    } catch (Exception x) {
      return false;
    }
  }

  static JSONObject problem(String code) throws JSONException {
    return new JSONObject().put("error", code);
  }

  static String key(String v) {
    if (
      !v.matches("[a-zA-Z0-9_.-]{1,120}") || v.equals(".") || v.equals("..")
    ) throw new IllegalArgumentException();
    return v;
  }

  static String view(String v) {
    if (
      PROTECTED.contains(v.toLowerCase(Locale.ROOT).split("__", 2)[0]) || PROTECTED.contains(v)
    ) throw new IllegalArgumentException();
    return key(v);
  }

  static String text(JSONObject d, String k, int n, boolean optional) throws JSONException {
    String v = d.optString(k, "");
    if (
      v.length() > n || v.indexOf(0) >= 0 || (!optional && v.trim().isEmpty())
    ) throw new IllegalArgumentException();
    return v;
  }

  static boolean has(JSONArray list, String k) {
    if (list != null) for (int i = 0; i < list.length(); i++) if (k.equals(list.optString(i))) return true;
    return false;
  }

  interface Transport {
    JSONObject send(String method, String path, JSONObject body) throws Exception;
  }

  static JSONObject call(String server, String op, JSONObject d) throws Exception {
    if (!enabled("tail", server)) return problem("readonly");
    return run(op, d, (method, path, body) -> send(server, method, path, body));
  }

  static JSONObject run(String op, JSONObject d, Transport api) throws Exception {
    if (!OPS.contains(op)) throw new SecurityException();
    if (op.equals("templates")) {
      JSONObject r = api.send("GET", "templates", null);
      if (r.has("error")) return r;
      JSONArray list = new JSONArray();
      JSONObject groups = r.getJSONObject("templates");
      for (String group : List.of("transcript", "study", "custom")) {
        JSONObject g = groups.optJSONObject(group);
        if (g == null) continue;
        for (Iterator<String> it = g.keys(); it.hasNext();) {
          String k = it.next();
          JSONObject item = g.optJSONObject(k);
          if (item == null) continue;
          try {
            view(k);
          } catch (IllegalArgumentException skip) {
            continue;
          }
          list.put(
            new JSONObject()
              .put("group", group)
              .put("id", k)
              .put("name", item.optString("name", k))
              .put("target", item.optString("target", "both"))
          );
        }
      }
      return new JSONObject()
        .put("templates", list)
        .put(
          "flash",
          r.optJSONObject("generation_options") != null &&
          r.getJSONObject("generation_options").optBoolean("flash_lite")
        );
    }
    String id = key(d.getString("id"));
    if (op.equals("job")) {
      JSONObject r = api.send("GET", "jobs/" + id, null);
      if (r.has("error")) return r;
      JSONObject job = r.getJSONObject("job"), result = job.optJSONObject("result");
      String status = job.getString("status");
      if (result != null && (result.optBoolean("skipped") || !result.optBoolean("ok", true))) status =
        "error";
      JSONObject out = new JSONObject().put("status", status);
      if (result != null && result.has("item_id")) out.put("item_id", result.optString("item_id"));
      if (result != null && result.has("filename")) out.put("filename", result.optString("filename"));
      return out;
    }
    if (!busy.add(id)) return problem("busy");
    try {
      String item = "items/" + id;
      JSONObject body = new JSONObject();
      switch (op) {
        case "ask":
        case "pin": {
          body.put("question", text(d, "question", 4000, false));
          if (op.equals("pin")) return api.send(
            "POST",
            item + "/pin-qa",
            body.put("answer", text(d, "answer", 48000, false))
          );
          return api.send(
            "POST",
            item + "/chat",
            body
              .put("quote", text(d, "quote", 4000, true))
              .put("history", new JSONArray())
              .put("mode", "free")
          );
        }
        case "memo":
        case "underline":
        case "editMemo":
        case "deleteMemo": {
          boolean mark = op.equals("underline"), create = op.equals("memo") || mark, delete = op.equals(
            "deleteMemo"
          );
          if (create) {
            body.put("action", "create").put("kind", mark ? "underline" : "memo");
            if (mark) body
              .put("view_key", view(d.getString("view")))
              .put(
                "anchor",
                new JSONObject()
                  .put("quote", text(d, "quote", 4000, false))
                  .put("prefix", text(d, "prefix", 64, true))
                  .put("suffix", text(d, "suffix", 64, true))
                  .put("multiple", d.optBoolean("multiple"))
              );
          } else {
            String aid = d.getString("annotation");
            if (!aid.matches("[0-9a-f]{32}")) return problem("invalid");
            JSONObject read = api.send("GET", item + "/annotations", null);
            if (read.has("error")) return read;
            JSONArray a = read.getJSONArray("annotations");
            boolean same = false;
            for (int i = 0; i < a.length(); i++) {
              JSONObject m = a.getJSONObject(i);
              if (m.optString("id").equals(aid) && m.getString("text").equals(d.getString("previous"))) same =
                true;
            }
            if (!same) return problem("conflict");
            body.put("id", aid).put("action", delete ? "delete" : "update");
          }
          if (!delete) body.put("text", text(d, "text", 4000, mark));
          return api.send("POST", item + "/annotations", body);
        }
        case "pdfExport":
          return api.send("POST", item + "/export-pdf", body.put("view_key", view(d.getString("view"))));
        case "saveBody":
        case "propose":
        case "applyProposal":
        case "undoProposal":
        case "generate":
        case "deleteView": {
          String v = view(d.getString("view"));
          boolean del = op.equals("deleteView");
          JSONObject latest = api.send("GET", item, null);
          if (latest.has("error")) return latest;
          if (!id.equals(latest.getJSONObject("meta").getString("id"))) return problem("conflict");
          JSONObject views = latest.getJSONObject("views");
          if (
            !d.has("previous") ||
            !Objects.equals(views.opt(v), d.isNull("previous") ? null : d.opt("previous"))
          ) return problem("conflict");
          if (!del && !op.equals("generate")) {
            if (!views.has(v) || !(views.opt(v) instanceof String)) return problem("conflict");
            body.put("view_key", v);
            if (!op.equals("propose") && !d.optBoolean("confirmed")) return problem("invalid");
            if (op.equals("saveBody")) return api.send(
              "PUT",
              item + "/view",
              body.put("content", text(d, "content", 400000, false))
            );
            String edit = item + "/edit-proposals";
            if (op.equals("undoProposal")) return api.send("POST", edit + "/undo", body);
            if (op.equals("propose")) return api.send(
              "POST",
              edit,
              body
                .put("expected_text", text(d, "previous", 100000, false))
                .put("instruction", text(d, "instruction", 2000, false))
            );
            String base = d.getString("base_hash");
            JSONArray edits = d.getJSONArray("edits");
            if (!base.matches("[0-9a-f]{64}") || edits.length() < 1 || edits.length() > 20) return problem(
              "invalid"
            );
            return api.send("POST", edit + "/apply", body.put("base_hash", base).put("edits", edits));
          }
          if (del && !has(latest.optJSONArray("deletable_views"), v)) return problem("protected");
          if (del) {
            if (!views.has(v) || !d.optBoolean("confirmed")) return problem("invalid");
            return api.send("DELETE", item + "/views/" + v, null);
          }
          if (views.has(v) && !d.optBoolean("confirmed")) return problem("conflict");
          String template = view(d.optString("template", v));
          String level = Study.option(d, "level", "standard", "beginner", "deep");
          String target = template.equals("study_guide") && !level.equals("standard")
            ? template + "__" + level
            : template;
          if (!v.equals(target)) return problem("conflict");
          body
            .put("template_key", template)
            .put("difficulty", level)
            .put("generation_model", Study.option(d, "model", "default", "flash_lite"));
          return api.send(
            "POST",
            item + "/generate",
            body
              .put("visual", Study.option(d, "visual", "none", "auto", "diagram", "image"))
              .put("custom_instruction", text(d, "instruction", 400, true))
          );
        }
        default:
          throw new SecurityException();
      }
    } finally {
      busy.remove(id);
    }
  }

  static JSONObject send(String server, String method, String path, JSONObject payload) throws Exception {
    if (!enabled("tail", server)) return problem("denied");
    HttpURLConnection c = (HttpURLConnection) new URL(server + "/api/" + path).openConnection(Proxy.NO_PROXY);
    boolean mutating = !method.equals("GET");
    try {
      c.setInstanceFollowRedirects(false);
      c.setUseCaches(false);
      c.setConnectTimeout(7500);
      c.setReadTimeout(
        path.endsWith("/chat") ||
          path.endsWith("/messages") ||
          path.endsWith("/edit-proposals") ||
          path.equals("rag/ask")
          ? 180000
          : 35000
      );
      c.setRequestMethod(method);
      c.setRequestProperty("Accept", "application/json");
      c.setRequestProperty("Cache-Control", "no-store");
      if (payload != null) {
        byte[] b = payload.toString().getBytes(StandardCharsets.UTF_8);
        c.setRequestProperty("Content-Type", "application/json");
        c.setDoOutput(true);
        c.setFixedLengthStreamingMode(b.length);
        try (OutputStream os = c.getOutputStream()) {
          os.write(b);
        }
      }
      int status = c.getResponseCode();
      if (status != 200 && status != 201 && status != 202) return problem(
        switch (status) {
          case 400, 422 -> "invalid";
          case 401, 403 -> "denied";
          case 404 -> "notfound";
          case 409 -> "conflict";
          default -> mutating ? "unknown" : "offline";
        }
      );
      try (InputStream in = c.getInputStream(); ByteArrayOutputStream out = new ByteArrayOutputStream()) {
        byte[] buf = new byte[8192];
        int n;
        while ((n = in.read(buf)) != -1) {
          if (out.size() + n > 12582912) throw new IOException();
          out.write(buf, 0, n);
        }
        JSONObject r = new JSONObject(out.toString("UTF-8"));
        if (!r.optBoolean("ok")) return problem("rejected");
        r.remove("error");
        return r;
      }
    } catch (IOException | JSONException bad) {
      return problem(mutating ? "unknown" : "offline");
    } finally {
      c.disconnect();
    }
  }
}
