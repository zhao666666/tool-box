/* JSON 工具 Worker：解析 / 格式化 / 压缩 / 错误定位 / 折叠索引，重活不占 UI 主线程。 */

/** 从 JSON.parse 异常信息中提取错误位置（各浏览器格式不同） */
function errorPosition(e, text) {
  var message = String((e && e.message) || "");
  // Chrome 新版 / Firefox 会直接给出真实的 line/column（如 "position 18 (line 3 column 7)"）
  var lineCol = /line (\d+)\s+column (\d+)/i.exec(message);
  if (lineCol) {
    return { line: parseInt(lineCol[1], 10), column: parseInt(lineCol[2], 10) };
  }
  var lineMatch = /line (\d+)/i.exec(message);
  var columnMatch = /column (\d+)/i.exec(message);
  if (lineMatch && columnMatch) {
    return { line: parseInt(lineMatch[1], 10), column: parseInt(columnMatch[1], 10) };
  }
  // 仅给出 position（旧版 V8）时，按换行符把绝对位置换算成行列（position 为 0 基偏移）
  var posMatch = /position (\d+)/i.exec(message);
  if (posMatch) {
    var pos = parseInt(posMatch[1], 10);
    if (!isFinite(pos) || pos < 0) pos = 0;
    pos = Math.min(pos, text.length);
    var upto = text.slice(0, pos);
    var lines = upto.split(/\r\n|\r|\n/);
    return { line: lines.length, column: lines[lines.length - 1].length + 1, pos: pos };
  }
  return { line: null, column: null };
}

/**
 * 为格式化输出构建折叠索引：扫描行首闭括号/行尾开括号配对。
 * 返回扁平数组 [openLine, closeLine, childCount, depth, ...]。
 * JSON.stringify 的缩进输出保证：开括号必在行尾、闭括号必在行首，
 * 因此行级扫描即可精确配对；单行的 {} / [] 不产生折叠区域。
 */
function buildFolds(text) {
  var folds = [];
  var stack = []; // { open, count, depth }
  var pos = 0, lineNo = 0;
  var n = text.length;
  while (pos < n) {
    var nl = text.indexOf("\n", pos);
    if (nl === -1) nl = n;
    var s = pos;
    while (s < nl && text.charCodeAt(s) === 32) s++;
    var fc = s < nl ? text.charCodeAt(s) : 0;
    if ((fc === 125 || fc === 93) && stack.length) { // '}' ']'
      var reg = stack.pop();
      folds.push(reg.open, lineNo, reg.count, reg.depth);
    }
    // 该行是某个容器的直接子项（值/键/嵌套容器的起始行）
    if (stack.length && fc && fc !== 125 && fc !== 93) stack[stack.length - 1].count++;
    var lc = nl > pos ? text.charCodeAt(nl - 1) : 0;
    if (lc === 123 || lc === 91) { // '{' '['
      stack.push({ open: lineNo, count: 0, depth: stack.length });
    }
    pos = nl + 1;
    lineNo++;
  }
  return folds;
}

/** UTF-8 字节数（统计标签为 B，中文等多字节字符需按字节而非 UTF-16 码元计数） */
var utf8Encoder = typeof TextEncoder !== "undefined" ? new TextEncoder() : null;
function utf8Size(text) {
  if (!text) return 0;
  return utf8Encoder ? utf8Encoder.encode(text).length : text.length;
}

function stats(text, result, elapsed) {
  return {
    inputSize: utf8Size(text),
    outputSize: result ? utf8Size(result) : 0,
    elapsedMs: Math.round(elapsed),
  };
}

self.onmessage = function (ev) {
  var msg = ev.data;
  var t0 = performance.now();
  var obj;
  try {
    obj = JSON.parse(msg.text);
  } catch (e) {
    self.postMessage({ id: msg.id, ok: false, message: e.message, error: errorPosition(e, msg.text) });
    return;
  }
  var elapsedParse = performance.now() - t0;

  if (msg.cmd === "validate") {
    self.postMessage({ id: msg.id, ok: true, stats: { inputSize: utf8Size(msg.text), elapsedMs: Math.round(elapsedParse) } });
    return;
  }
  var result = msg.cmd === "minify" ? JSON.stringify(obj) : JSON.stringify(obj, null, msg.indent || 2);
  var folds = msg.cmd === "minify" ? [] : buildFolds(result);
  self.postMessage({
    id: msg.id,
    ok: true,
    result: result,
    folds: folds,
    stats: Object.assign(stats(msg.text, result, performance.now() - t0), { parseMs: Math.round(elapsedParse) }),
  });
};
