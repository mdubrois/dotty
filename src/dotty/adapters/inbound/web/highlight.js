/** Colors Python code and logs. Text is always inserted as text, never as HTML. */

import { element } from "./dom.js";

const KEYWORDS = new Set(("and as assert async await break case class continue def del elif else except finally for "
  + "from global if import in is lambda match nonlocal not or pass raise return try while with yield").split(" "));
const CONSTANTS = new Set(["True", "False", "None", "self", "cls"]);
const BUILTINS = new Set(("abs all any bool bytes callable chr dict dir divmod enumerate filter float format frozenset "
  + "getattr hasattr hash hex id input int isinstance issubclass iter len list map max min next object open ord pow "
  + "print property range repr reversed round set setattr slice sorted staticmethod str sum super tuple type vars "
  + "zip").split(" "));
/** The names of the groups are the kinds of token. A text may still miss its last quote. */
const TOKEN = new RegExp([
  /(?<comment>#[^\n]*)/,
  /(?<string>[rbfut]{0,2}(?:"""(?:\\[^]|[^\\])*?(?:"""|$)|'''(?:\\[^]|[^\\])*?(?:'''|$)|"(?:\\[^]|[^"\\\n])*"?|'(?:\\[^]|[^'\\\n])*'?))/,
  /(?<number>(?:0[xob][\da-f_]+|(?:\d[\d_]*\.?[\d_]*|\.\d[\d_]*)(?:e[+-]?\d+)?j?))/,
  /(?<decorator>(?<=(?:^|\n)[ \t]*)@[\w.]+)/,
  /(?<word>[\p{L}_][\p{L}\p{N}_]*)/,
].map((part) => part.source).join("|"), "giu");
const FILE_LINE = /^(\s*File )(".*")(, line )(\d+)(?:(, in )(.*))?$/;
const LEVEL = /^(debug|info|warning|error|critical)(: )/;

function kind_of_word(word, before) {
  if (before === "def" || before === "class") return "name";
  if (KEYWORDS.has(word)) return "keyword";
  if (CONSTANTS.has(word)) return "constant";
  return BUILTINS.has(word) ? "builtin" : "";
}

/** Return Python code as a list of `[kind, text]`. Joining the texts gives the code. */
export function python_tokens(code) {
  const tokens = [];
  let end = 0;
  let before = "";
  for (const { 0: text, index, groups } of code.matchAll(TOKEN)) {
    if (index > end) tokens.push(["", code.slice(end, index)]);
    const [kind] = Object.entries(groups).find(([, value]) => value !== undefined);
    // The name of an attribute can be that of a builtin.
    const is_attribute = code[index - 1] === ".";
    tokens.push([kind !== "word" ? kind : is_attribute ? "" : kind_of_word(text, before), text]);
    before = text;
    end = index + text.length;
  }
  if (end < code.length) tokens.push(["", code.slice(end)]);
  return tokens;
}

/** Return a log as a list of `[kind, text]`, with its levels and Python tracebacks. */
export function log_tokens(log) {
  const tokens = [];
  let in_traceback = false;
  log.split("\n").forEach((whole, index) => {
    if (index) tokens.push(["", "\n"]);
    const level = LEVEL.exec(whole);
    if (level) tokens.push([`level_${level[1]}`, level[1]], ["", level[2]]);
    const line = level ? whole.slice(level[0].length) : whole;
    const file = FILE_LINE.exec(line);
    if (/^\s*Traceback \(most recent call last\):$/.test(line)) {
      in_traceback = true;
      tokens.push(["trace", line]);
    } else if (file) {
      // A syntax error names its file without a traceback.
      in_traceback = true;
      const [, start, path, middle, number, link = "", name = ""] = file;
      tokens.push(["", start], ["string", path], ["", middle], ["number", number], ["", link], ["name", name]);
    } else if (!in_traceback || !line.trim()) tokens.push(["", line]);
    else if (/^\s+[~^][\s~^]*$/.test(line)) tokens.push(["mark", line]);
    else if (/^\s/.test(line)) tokens.push(...python_tokens(line));
    else {
      // The first line that is not indented is the error itself.
      in_traceback = false;
      const name = /^[\w.]+(?=:|$)/.exec(line)?.[0] ?? "";
      tokens.push(["error", name], ["", line.slice(name.length)]);
    }
  });
  return tokens.filter(([, text]) => text);
}

/** Return the nodes that show tokens. */
export function colored(tokens) {
  return tokens.map(([kind, text]) => (kind ? element("span", { className: `tok_${kind}` }, text) : text));
}
