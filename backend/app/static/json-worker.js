/* JSON 工具 Worker：解析 / 格式化 / 压缩 / 错误定位 / 折叠索引，重活不占 UI 主线程。 */

/** 从 JSON.parse 异常信息中提取字节位置（各浏览器格式不同） */
function errorPosition(e, text) {
  var m = /position (\d+)/i.exec(e.message);
  if (!m) m = /column (\d+)/i.exec(e.message);
  if (m) {
    var pos = parseInt(m[1], 10);
    if (/column/i.test(e.message) && /line (\d+)/i.test(e.message)) {
      var line = parseInt(/line (\d+)/i.exec(e.message)[1], 10);
      return { line: line, column: pos + 1 };
    }
    // position → 行列
    var upto = text.slice(0, Math.min(pos, text.length));
    var lines = upto.split("\n");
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

function stats(text, result, elapsed) {
  return {
    inputSize: text.length,
    outputSize: result ? result.length : 0,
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
    self.postMessage({ id: msg.id, ok: true, stats: { inputSize: msg.text.length, elapsedMs: Math.round(elapsedParse) } });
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
