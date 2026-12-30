/** Splits a stream of JSON objects, however they are spaced, and yields each one. */
export function jsonSplitter(onObject) {
  let buf = "", depth = 0, inString = false, escaped = false;
  return (chunk) => {
    for (const ch of String(chunk)) {
      if (!depth && ch !== "{") continue;
      buf += ch;
      if (inString) {
        if (escaped) escaped = false;
        else if (ch === "\\") escaped = true;
        else if (ch === '"') inString = false;
      } else if (ch === '"') inString = true;
      else if (ch === "{") depth++;
      else if (ch === "}" && --depth === 0) {
        try { onObject(JSON.parse(buf)); } catch { /* not an event */ }
        buf = "";
      }
    }
  };
}
