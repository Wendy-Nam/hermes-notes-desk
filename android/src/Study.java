package org.notesdesk.mobile;

import static org.notesdesk.mobile.NotesApi.*;

import java.util.*;
import org.json.*;

/** Concrete NotesDesk contracts. Session identifiers are per conversation, request identifiers per turn. */
final class Study {

  static final Set<String> OPS = Set.of(
    "threads",
    "thread",
    "newThread",
    "removeThread",
    "reply",
    "compare",
    "rollup"
  );
  private static final String SESSIONS = "tutor/sessions";

  private static String uuid(JSONObject data, String name) throws JSONException {
    String s = data.getString(name);
    if (!s.matches("[a-f0-9]{32}")) throw new IllegalArgumentException();
    return s;
  }

  static String option(JSONObject d, String k, String fallback, String... allowed) throws JSONException {
    String v = d.optString(k, fallback);
    if (!v.equals(fallback) && !Arrays.asList(allowed).contains(v)) throw new IllegalArgumentException();
    return v;
  }

  static JSONObject run(String op, JSONObject d, Transport http) throws Exception {
    JSONObject b = new JSONObject();
    switch (op) {
      case "threads":
        return http.send("GET", SESSIONS, null);
      case "thread":
        return http.send("GET", SESSIONS + "/" + uuid(d, "session"), null);
      case "removeThread":
        if (!d.optBoolean("confirmed")) return problem("invalid");
        return http.send("DELETE", SESSIONS + "/" + uuid(d, "session"), null);
      case "newThread": {
        String kind = option(d, "kind", "tutor", "search"), scope = option(d, "scope", "all", "note");
        if (scope.equals("note")) {
          if (kind.equals("search")) throw new IllegalArgumentException();
          b.put("item_id", key(d.getString("id")));
          if (!d.optString("view").isEmpty()) b.put("view_key", view(d.getString("view")));
        }
        return http.send(
          "POST",
          SESSIONS,
          b.put("kind", kind).put("scope", scope).put("client_session_id", uuid(d, "client"))
        );
      }
      case "reply": {
        b.put("question", text(d, "question", 6000, false)).put("request_id", uuid(d, "turn"));
        b.put("mode", option(d, "mode", "auto", "free", "analogy", "work", "evidence", "quiz", "search"));
        return http.send("POST", SESSIONS + "/" + uuid(d, "session") + "/messages", b);
      }
      case "compare":
      case "rollup": {
        JSONArray ids = d.getJSONArray("ids");
        Set<String> unique = new LinkedHashSet<>();
        if (ids.length() < 2 || ids.length() > 30) return problem("invalid");
        for (int n = 0; n < ids.length(); n++) if (!unique.add(key(ids.getString(n)))) return problem(
          "invalid"
        );
        b.put("item_ids", new JSONArray(unique));
        if (op.equals("rollup")) {
          if (!d.optBoolean("confirmed")) return problem("invalid");
          return http.send("POST", "series/rollup", b.put("title", text(d, "title", 180, false)));
        }
        return http.send(
          "POST",
          "rag/ask",
          b
            .put("question", text(d, "question", 4000, false))
            .put("top_k", Math.min(24, Math.max(8, unique.size() * 2)))
        );
      }
      default:
        throw new SecurityException();
    }
  }
}
