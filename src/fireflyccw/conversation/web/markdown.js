"use strict";
(() => {
  const SAFE_URL = /^https?:\/\/[^\s<>"]+$/i;
  const FIGURE_URL = /^firefly-figure:\/\/([0-9a-f]{32}\.png)$/;
  function isStandaloneFigure(line) {
    const image = /^!\[([^\]\r\n]*)\]\(([^)\r\n]*)\)$/.exec(String(line || "").trim());
    return image && FIGURE_URL.exec(image[2]) ? image : null;
  }

  const MATH_SYMBOLS = {
    to: "→", rightarrow: "→", leftarrow: "←", gets: "←", leftrightarrow: "↔", Rightarrow: "⇒", Leftarrow: "⇐",
    Leftrightarrow: "⇔", iff: "⇔", longrightarrow: "⟶", longleftarrow: "⟵", mapsto: "↦", rightleftharpoons: "⇌",
    uparrow: "↑", downarrow: "↓", nearrow: "↗", searrow: "↘", nwarrow: "↖", swarrow: "↙", le: "≤", leq: "≤",
    ge: "≥", geq: "≥", neq: "≠", ne: "≠", approx: "≈", sim: "∼", simeq: "≃", equiv: "≡", propto: "∝",
    ll: "≪", gg: "≫", pm: "±", mp: "∓", times: "×", cdot: "·", div: "÷", circ: "∘", oplus: "⊕", otimes: "⊗",
    infty: "∞", partial: "∂", nabla: "∇", forall: "∀", exists: "∃", in: "∈", notin: "∉", subset: "⊂", subseteq: "⊆",
    supset: "⊃", supseteq: "⊇", cup: "∪", cap: "∩", emptyset: "∅", varnothing: "∅", ldots: "…", dots: "…", cdots: "⋯",
    sum: "∑", prod: "∏", int: "∫", oint: "∮", langle: "⟨", rangle: "⟩", percent: "%", "%": "%", _: "_", "{": "{", "}": "}",
    alpha: "α", beta: "β", gamma: "γ", delta: "δ", epsilon: "ε", varepsilon: "ϵ", zeta: "ζ", eta: "η", theta: "θ", vartheta: "ϑ",
    iota: "ι", kappa: "κ", varkappa: "ϰ", lambda: "λ", mu: "μ", nu: "ν", xi: "ξ", omicron: "ο", pi: "π", varpi: "ϖ",
    rho: "ρ", varrho: "ϱ", sigma: "σ", varsigma: "ς", tau: "τ", upsilon: "υ", phi: "φ", varphi: "ϕ", chi: "χ", psi: "ψ", omega: "ω",
    Gamma: "Γ", Delta: "Δ", Theta: "Θ", Lambda: "Λ", Xi: "Ξ", Pi: "Π", Sigma: "Σ", Upsilon: "Υ", Phi: "Φ", Psi: "Ψ", Omega: "Ω",
  };
  const MATH_OPERATORS = new Set(["log", "ln", "exp", "sin", "cos", "tan", "max", "min", "sup", "inf", "lim", "arg", "det", "Pr"]);
  const MATH_SPACE_CLASSES = {",": "md-math-space-thin", ";": "md-math-space-med", ":": "md-math-space-med", quad: "md-math-space-quad", qquad: "md-math-space-qquad"};
  const MATH_BLACKBOARD = {R: "ℝ", N: "ℕ", Z: "ℤ", Q: "ℚ", C: "ℂ", E: "𝔼", P: "ℙ"};

  function mathText(parent, text, className = "") {
    const node = document.createElement("span");
    if (className) node.className = className;
    node.textContent = text;
    parent.append(node);
    return node;
  }

  function balancedGroup(text, start) {
    if (text[start] !== "{") return null;
    let depth = 0;
    for (let i = start; i < text.length; i++) {
      if (text[i] === "\\" && i + 1 < text.length) { i++; continue; }
      if (text[i] === "{") depth++;
      if (text[i] === "}" && --depth === 0) return {content: text.slice(start + 1, i), end: i + 1};
    }
    return null;
  }

  function mathArgument(text, index) {
    let i = index;
    while (i < text.length && /\s/.test(text[i])) i++;
    if (text[i] === "{") return balancedGroup(text, i) || {content: text.slice(i + 1), end: text.length};
    if (i >= text.length) return {content: "", end: i};
    if (text[i] === "\\") {
      if (i + 1 < text.length && /[A-Za-z]/.test(text[i + 1])) {
        const match = /^[A-Za-z]+/.exec(text.slice(i + 1));
        return {content: text.slice(i, i + match[0].length + 1), end: i + match[0].length + 1};
      }
      return {content: text.slice(i, i + 2), end: Math.min(i + 2, text.length)};
    }
    return {content: text[i], end: i + 1};
  }

  function appendMathContent(parent, source) {
    const atoms = [];
    const add = node => { parent.append(node); atoms.push(node); return node; };
    const appendGroup = (content, className = "") => {
      const group = document.createElement("span");
      if (className) group.className = className;
      appendMathContent(group, content);
      return add(group);
    };
    const attachScript = (tag, content) => {
      let base = atoms[atoms.length - 1];
      if (!base) { mathText(parent, tag === "sup" ? `^${content}` : `_${content}`); return; }
      if (base.nodeType === 3) {
        const wrap = document.createElement("span");
        parent.replaceChild(wrap, base);
        wrap.append(base);
        atoms[atoms.length - 1] = base = wrap;
      }
      const script = document.createElement(tag);
      script.className = tag === "sup" ? "md-math-sup" : "md-math-sub";
      appendMathContent(script, tag === "sup" && content.trim() === "\\circ" ? "°" : content);
      base.append(script);
    };
    const appendFraction = (num, den) => {
      const frac = document.createElement("span"); frac.className = "md-math-frac";
      const numerator = document.createElement("span"); numerator.className = "md-math-num";
      const denominator = document.createElement("span"); denominator.className = "md-math-den";
      appendMathContent(numerator, num); appendMathContent(denominator, den); frac.append(numerator, denominator); add(frac);
    };
    const appendSqrt = (index, radicand) => {
      const root = document.createElement("span"); root.className = "md-math-sqrt";
      if (index) { const degree = document.createElement("span"); degree.className = "md-math-root-index"; appendMathContent(degree, index); root.append(degree); }
      mathText(root, "√", "md-math-root");
      const body = document.createElement("span"); body.className = "md-math-radicand"; appendMathContent(body, radicand); root.append(body); add(root);
    };
    const appendChemical = content => {
      const node = document.createElement("span"); node.className = "md-math-chem";
      let i = 0;
      let lastAtom = null;
      while (i < content.length) {
        const arrow = /^(<=>|<->|->|<-)/.exec(content.slice(i));
        if (arrow) { lastAtom = mathText(node, arrow[1] === "->" ? "→" : arrow[1] === "<-" ? "←" : "⇌"); i += arrow[1].length; continue; }
        if (/\s/.test(content[i])) { mathText(node, content[i++]); lastAtom = null; continue; }
        if (content[i] === "^" || content[i] === "_") {
          const marker = content[i];
          const arg = mathArgument(content, i + 1); i = arg.end;
          if (lastAtom) {
            const script = document.createElement(marker === "^" ? "sup" : "sub");
            script.className = script.tagName.toLowerCase() === "sup" ? "md-math-sup" : "md-math-sub";
            appendMathContent(script, arg.content); lastAtom.append(script);
          }
          continue;
        }
        if (/\d/.test(content[i]) && lastAtom) {
          let digits = "";
          while (i < content.length && /\d/.test(content[i])) digits += content[i++];
          const sub = document.createElement("sub"); sub.className = "md-math-sub"; sub.textContent = digits; lastAtom.append(sub); continue;
        }
        if ((content[i] === "+" || content[i] === "-") && lastAtom) {
          const sup = document.createElement("sup"); sup.className = "md-math-sup"; sup.textContent = content[i++] === "+" ? "+" : "−"; lastAtom.append(sup); continue;
        }
        lastAtom = mathText(node, content[i++]);
      }
      add(node);
    };
    const appendEnvironment = (name, content) => {
      const matrix = document.createElement("span"); matrix.className = `md-math-matrix md-math-${name}`;
      const rowsNode = document.createElement("span"); rowsNode.className = "md-math-rows";
      const rows = content.split(/\\\\/).map(row => row.trim()).filter(Boolean);
      rows.forEach((row, rowIndex) => {
        const line = document.createElement("span"); line.className = "md-math-row";
        row.split("&").forEach((cell, cellIndex) => {
          if (cellIndex) mathText(line, " ", "md-math-cell-gap");
          const cellNode = document.createElement("span"); cellNode.className = "md-math-cell"; appendMathContent(cellNode, cell.trim()); line.append(cellNode);
        });
        rowsNode.append(line);
        if (rowIndex < rows.length - 1) mathText(rowsNode, " ", "md-math-row-gap");
      });
      matrix.append(rowsNode);
      add(matrix);
    };
    let i = 0;
    while (i < source.length) {
      const ch = source[i];
      if (ch === "^" || ch === "_") { const arg = mathArgument(source, i + 1); attachScript(ch === "^" ? "sup" : "sub", arg.content); i = arg.end; continue; }
      if (ch === "\\") {
        if (i + 1 >= source.length) { mathText(parent, "\\"); break; }
        if (source[i + 1] === "\\") { i += 2; continue; }
        if (!/[A-Za-z]/.test(source[i + 1])) {
          const escaped = source[i + 1];
          if (MATH_SPACE_CLASSES[escaped]) mathText(parent, " ", MATH_SPACE_CLASSES[escaped]);
          else {
            const node = mathText(parent, MATH_SYMBOLS[escaped] || escaped);
            if (!/\s/.test(escaped)) atoms.push(node);
          }
          i += 2;
          continue;
        }
        const match = /^[A-Za-z]+/.exec(source.slice(i + 1));
        const command = match[0]; i += command.length + 1;
        if (command === "frac" || command === "dfrac" || command === "tfrac") { const num = mathArgument(source, i); i = num.end; const den = mathArgument(source, i); i = den.end; appendFraction(num.content, den.content); continue; }
        if (command === "sqrt") {
          let index = "";
          if (source[i] === "[") { const end = source.indexOf("]", i + 1); if (end !== -1) { index = source.slice(i + 1, end); i = end + 1; } }
          const arg = mathArgument(source, i); i = arg.end; appendSqrt(index, arg.content); continue;
        }
        if (["text", "mathrm", "textrm", "operatorname", "mathbf", "boldsymbol", "bm", "mathit", "mathcal", "mathbb"].includes(command)) {
          const arg = mathArgument(source, i); i = arg.end;
          const className = command === "text" || command === "mathrm" || command === "textrm" || command === "operatorname" ? "md-math-roman" : `md-math-${command}`;
          if (command === "mathbb" && MATH_BLACKBOARD[arg.content]) add(mathText(parent, MATH_BLACKBOARD[arg.content], "md-math-blackboard")); else appendGroup(arg.content, className);
          continue;
        }
        if (command === "ce") { const arg = mathArgument(source, i); i = arg.end; appendChemical(arg.content); continue; }
        if (command === "begin") {
          const env = mathArgument(source, i); i = env.end; const endToken = `\\end{${env.content}}`; const end = source.indexOf(endToken, i);
          if (end !== -1) { appendEnvironment(env.content, source.slice(i, end)); i = end + endToken.length; continue; }
        }
        if (command === "left" || command === "right" || /^(?:big|Big|bigg|Bigg)(?:l|r)?$/.test(command)) {
          while (i < source.length && /\s/.test(source[i])) i++;
          let delimiter = "";
          if (source[i] === "\\") {
            const escaped = source[i + 1];
            if (/[A-Za-z]/.test(escaped || "")) {
              const delimMatch = /^[A-Za-z]+/.exec(source.slice(i + 1));
              const delimCommand = delimMatch[0];
              delimiter = MATH_SYMBOLS[delimCommand] || delimCommand;
              i += delimCommand.length + 1;
            } else {
              delimiter = MATH_SYMBOLS[escaped] || escaped || "";
              i += 2;
            }
          } else {
            delimiter = source[i] || "";
            i++;
          }
          if (delimiter !== ".") add(mathText(parent, delimiter));
          continue;
        }
        if (["hat", "bar", "tilde", "vec", "dot", "ddot", "overline", "underline"].includes(command)) {
          const arg = mathArgument(source, i); i = arg.end;
          const accent = document.createElement("span"); accent.className = `md-math-accent md-math-${command}`;
          const body = document.createElement("span"); body.className = "md-math-accent-body"; appendMathContent(body, arg.content);
          if (["bar", "overline", "underline"].includes(command)) accent.append(body);
          else {
            const mark = document.createElement("span"); mark.className = "md-math-accent-mark";
            mark.textContent = {hat: "^", tilde: "~", vec: "→", dot: "·", ddot: "¨"}[command] || "";
            accent.append(mark, body);
          }
          add(accent); continue;
        }
        if (MATH_SPACE_CLASSES[command]) { mathText(parent, " ", MATH_SPACE_CLASSES[command]); continue; }
        if (MATH_OPERATORS.has(command)) { add(mathText(parent, command, "md-math-operator")); continue; }
        if (MATH_SYMBOLS[command]) { add(mathText(parent, MATH_SYMBOLS[command])); continue; }
        add(mathText(parent, `\\${command}`)); continue;
      }
      if (ch === "{") {
        const group = balancedGroup(source, i);
        if (group) { appendGroup(group.content); i = group.end; continue; }
      }
      const node = add(mathText(parent, ch === "-" ? "−" : ch, "md-math-char"));
      if (/\s/.test(ch)) atoms.pop();
      i++;
    }
  }

  function mathNode(source, block = false) {
    const node = document.createElement(block ? "div" : "span");
    node.className = block ? "md-math-block" : "md-math";
    node.setAttribute("role", "math");
    node.setAttribute("aria-label", source.trim());
    appendMathContent(node, source.trim());
    return node;
  }

  function findMath(text, start) {
    if (text[start] === "\\" && (text[start + 1] === "(" || text[start + 1] === "[")) {
      const close = text[start + 1] === "(" ? "\\)" : "\\]";
      const end = text.indexOf(close, start + 2);
      return end === -1 ? null : {end: end + 2, source: text.slice(start + 2, end)};
    }
    if (text[start] !== "$" || text[start - 1] === "\\") return null;
    const double = text[start + 1] === "$";
    const open = double ? 2 : 1;
    if (!text[start + open] || /\s/.test(text[start + open])) return null;
    const close = double ? "$$" : "$";
    let end = text.indexOf(close, start + open);
    while (end !== -1 && text[end - 1] === "\\") end = text.indexOf(close, end + close.length);
    if (end === -1 || end === start + open || /\s/.test(text[end - 1])) return null;
    if (!double && text.indexOf("`", start + open) !== -1 && text.indexOf("`", start + open) < end) return null;
    const source = text.slice(start + open, end);
    if (!double && /^\d[\d., ]*$/.test(source)) return null;
    const withoutEscapedCurrency = source.replace(/\\\$/g, "");
    if (
      !double
      && /^\d/.test(source)
      && /[A-Za-z\u4e00-\u9fff]/.test(source)
      && !/(?:\\[A-Za-z]+|[\^_=<>±×÷·])/.test(withoutEscapedCurrency)
    ) return null;
    return {end: end + close.length, source};
  }

  function figureImage(alt, match) {
    const img = document.createElement("img");
    img.className = "md-figure-img";
    img.dataset.figureId = match[1];
    img.alt = alt || "论文图表";
    img.loading = "lazy";
    img.title = "点击放大查看";
    img.tabIndex = 0;
    img.setAttribute("role", "button");
    return img;
  }

  const DOI = /^(?:https?:\/\/(?:dx\.)?doi\.org\/|doi[:：]\s*)?(10\.\d{4,9}\/[^\s<>"]+)$/i;
  const BARE_REFERENCE = /\b(?:https?:\/\/|10\.\d{4,9}\/)[^\s<>"`。，；：！？、（）【】《》“”‘’]+/iy;

  function externalLink(url, label = "") {
    if (!SAFE_URL.test(url)) return null;
    const link = document.createElement("a");
    link.href = url;
    if (link.hostname === "") return null;
    link.className = "md-link";
    link.target = "_blank";
    link.rel = "noopener noreferrer";
    if (label) link.textContent = label;
    return link;
  }

  function referenceLink(value, {normalizeDoi = true} = {}) {
    const doi = normalizeDoi && DOI.exec(value)?.[1];
    if (!doi) return externalLink(value, value);
    const link = externalLink(`https://doi.org/${doi}`, doi);
    link.classList.add("md-doi-link");
    link.title = "在本地浏览器中打开 DOI";
    return link;
  }

  // Keep balanced parentheses in article paths and DOI suffixes, but not surrounding prose.
  function bareReferenceAt(text, index) {
    BARE_REFERENCE.lastIndex = index;
    const match = BARE_REFERENCE.exec(text);
    if (!match) return null;
    let value = match[0];
    const pairs = {"(": ")", "[": "]", "{": "}"}, stack = [];
    for (let i = 0; i < value.length; i++) {
      const ch = value[i];
      if (pairs[ch]) stack.push(pairs[ch]);
      else if (")]}".includes(ch) && stack.pop() !== ch) {
        value = value.slice(0, i);
        break;
      }
    }
    value = value.replace(/[.,;:!?'*]+$/, "");
    const node = referenceLink(value, {normalizeDoi: value.startsWith("10.")});
    return node && {node, end: index + value.length};
  }

  const IMPACT = /\bIF(?:\s*[:：]\s*|\s+)(\d+(?:\.\d+)?)\b(?!\.\d)/y;
  const QUARTILE = /\b(SCI|JCR|SSCI|AHCI|ESCI)\s*(?:[:：]\s*)?(Q[1-4])\b/iy;
  const CAS = /中科院(?:\s*分区(?:升级版)?(?:\s*[:：])?)?\s*(?:[\u4e00-\u9fff]{2,14}\s*)?[1-4]区(?:\s*Top\b)?/iy;
  const XR = /新锐(?:\s*(?:2026|分区))?(?:\s*[:：])?\s*(?:[\u4e00-\u9fff]{2,14}\s*)?[1-4]区(?:\s*Top\b)?/iy;
  const METRIC_CLOSE = {"(": ")", "（": "）", "[": "]"};
  const METRIC_SEPARATOR = /[,，|/·;；]\s*/y;

  function metricAt(text, index) {
    const pattern = text[index] === "I" ? IMPACT : text[index] === "中" ? CAS : text[index] === "新" ? XR : QUARTILE;
    pattern.lastIndex = index;
    const match = pattern.exec(text);
    if (!match) return null;
    const node = document.createElement("span");
    node.className = "md-metric-badge";
    if (pattern === IMPACT) {
      node.classList.add("is-if");
      node.textContent = `IF ${match[1]}`;
    } else if (pattern === QUARTILE) {
      node.classList.add("is-jcr");
      node.textContent = `${match[1]} ${match[2]}`.toUpperCase();
    } else {
      node.classList.add("is-cas");
      if (pattern === XR) node.classList.add("is-xr");
      if (/top$/i.test(match[0])) node.classList.add("is-top");
      node.textContent = match[0].replace(/\s+/g, " ").replace(/\s*top$/i, " Top");
    }
    return {node, end: pattern.lastIndex};
  }

  function metricsAt(text, index) {
    const close = METRIC_CLOSE[text[index]];
    if (!close) return metricAt(text, index);
    let pos = index + 1;
    while (/\s/.test(text[pos])) pos++;
    const badges = [];
    while (pos < text.length) {
      const metric = metricAt(text, pos);
      if (!metric) return null;
      badges.push(metric.node);
      pos = metric.end;
      while (/\s/.test(text[pos])) pos++;
      if (text[pos] === close) {
        const node = document.createElement("span");
        node.className = "md-metric-group";
        node.append(...badges);
        return {node, end: pos + 1};
      }
      METRIC_SEPARATOR.lastIndex = pos;
      if (!METRIC_SEPARATOR.test(text)) return null;
      pos = METRIC_SEPARATOR.lastIndex;
    }
    return null;
  }

  function appendInline(parent, text, depth = 0, mode = "markdown") {
    if (!text) return;
    if (depth > 6) {
      parent.append(document.createTextNode(text));
      return;
    }

    let i = 0;
    let buffer = "";
    const flush = () => {
      if (buffer) {
        parent.append(document.createTextNode(buffer));
        buffer = "";
      }
    };

    const len = text.length;
    while (i < len) {
      const ch = text[i];

      // Inline code must win over math so literal formulas stay literal.
      if (ch === "`") {
        let ticks = 1;
        while (i + ticks < len && text[i + ticks] === "`") ticks++;
        const delim = "`".repeat(ticks);
        const end = text.indexOf(delim, i + ticks);
        if (end !== -1) {
          flush();
          let codeText = text.slice(i + ticks, end);
          if (codeText.length >= 2 && codeText.startsWith(" ") && codeText.endsWith(" ") && codeText.trim()) {
            codeText = codeText.slice(1, -1);
          }
          if (mode !== "label") {
            const metric = metricsAt(codeText, 0);
            const reference = metric?.end === codeText.length ? metric.node : referenceLink(codeText);
            if (reference || mode === "plain") {
              parent.append(reference || document.createTextNode(text.slice(i, end + ticks)));
              i = end + ticks;
              continue;
            }
          }
          const code = document.createElement("code");
          code.className = "md-inline-code";
          const diff = /^([+-]\d+)(?:\s+([+-]\d+))?$/.exec(codeText);
          const pathLike = codeText.length > 1
            && !/^https?:\/\//i.test(codeText)
            && !/[<>]/.test(codeText)
            && (
              /^(?:[A-Za-z]:[\\/]|\\\\|\/|\.\.?[\\/]|~[\\/])/.test(codeText)
              || (/[\\/]/.test(codeText) && /[A-Za-z_\u4e00-\u9fff]/.test(codeText))
              || /\.(?:md|markdown|py|js|ts|tsx|jsx|css|html|htm|json|pdf|docx|xlsx|pptx|csv|txt|tex|toml|yml|yaml|ini|sqlite|sql|sh|cmd|png|jpg|jpeg|webp|svg)$/i.test(codeText)
            );
          if (diff) {
            code.classList.add("md-inline-code-diff");
            for (const token of [diff[1], diff[2]]) {
              if (!token) continue;
              if (code.childNodes.length) code.append(document.createTextNode(" "));
              const part = document.createElement("span");
              part.className = token[0] === "+" ? "md-diff-add" : "md-diff-del";
              if (token.slice(1) === "0") part.classList.add("md-diff-zero");
              part.textContent = token;
              code.append(part);
            }
          } else {
            if (pathLike) code.classList.add("md-inline-code-path");
            code.textContent = codeText;
          }
          parent.append(code);
          i = end + ticks;
          continue;
        }
      }

      // Math must be recognized before Markdown escapes/emphasis.
      if (mode !== "plain" && (ch === "$" || ch === "\\")) {
        const formula = findMath(text, i);
        if (formula) {
          flush();
          parent.append(mathNode(formula.source));
          i = formula.end;
          continue;
        }
      }

      if (mode !== "plain" && ch === "\\" && text[i + 1] === "$") {
        buffer += "$";
        i += 2;
        continue;
      }

      // Backslash escape for Markdown punctuation
      if (mode !== "plain" && ch === "\\" && i + 1 < len && /[\\`*_{}[\]()#+\-.!~|>]/.test(text[i + 1])) {
        buffer += text[i + 1];
        i += 2;
        continue;
      }

      // Consume rejected images as text so they cannot become tracking links.
      if (ch === "!" && text[i + 1] === "[") {
        const image = /^!\[([^\]\r\n]*)\]\(([^)\r\n]*)\)/.exec(text.slice(i));
        if (image) {
          const match = FIGURE_URL.exec(image[2]);
          if (match && mode !== "plain") {
            flush();
            parent.append(figureImage(image[1], match));
          } else {
            buffer += image[0];
          }
          i += image[0].length;
          continue;
        }
      }

      // Links: [label](https://...)
      if (mode !== "label" && ch === "[") {
        const closeBracket = text.indexOf("]", i + 1);
        if (closeBracket !== -1 && text[closeBracket + 1] === "(") {
          let closeParen = closeBracket + 2, level = 1;
          for (; closeParen < len; closeParen++) {
            if (text[closeParen] === "(") level++;
            if (text[closeParen] === ")" && --level === 0) break;
          }
          if (closeParen < len) {
            const label = text.slice(i + 1, closeBracket);
            const url = text.slice(closeBracket + 2, closeParen).trim();
            const link = label && externalLink(url);
            if (link) {
              flush();
              appendInline(link, label, depth + 1, "label");
              parent.append(link);
              i = closeParen + 1;
              continue;
            }
          }
        }
      }

      if (mode !== "label" && /[hH1ISsJjAaEe中新(（\[]/.test(ch)) {
        const token = /[hH1]/.test(ch) ? bareReferenceAt(text, i) : metricsAt(text, i);
        if (token) {
          flush();
          parent.append(token.node);
          i = token.end;
          continue;
        }
      }
      if (mode === "plain") {
        buffer += ch;
        i++;
        continue;
      }

      // Bold + Italic: ***text*** or ___text___
      if ((ch === "*" || ch === "_") && text.slice(i, i + 3) === ch.repeat(3)) {
        const delim = ch.repeat(3);
        const end = findClosing(text, delim, i + 3, ch === "_");
        if (end !== -1) {
          flush();
          const strong = document.createElement("strong");
          const em = document.createElement("em");
          appendInline(em, text.slice(i + 3, end), depth + 1, mode);
          strong.append(em);
          parent.append(strong);
          i = end + 3;
          continue;
        }
      }

      // Bold: **text** or __text__
      if ((ch === "*" || ch === "_") && text[i + 1] === ch) {
        const delim = ch + ch;
        const end = findClosing(text, delim, i + 2, ch === "_");
        if (end !== -1) {
          flush();
          const strong = document.createElement("strong");
          appendInline(strong, text.slice(i + 2, end), depth + 1, mode);
          parent.append(strong);
          i = end + 2;
          continue;
        }
      }

      // Strikethrough: ~~text~~
      if (ch === "~" && text[i + 1] === "~") {
        const end = findClosing(text, "~~", i + 2, false);
        if (end !== -1) {
          flush();
          const del = document.createElement("del");
          appendInline(del, text.slice(i + 2, end), depth + 1, mode);
          parent.append(del);
          i = end + 2;
          continue;
        }
      }

      // Italic: *text* or _text_
      if (ch === "*" || ch === "_") {
        const prev = i > 0 ? text[i - 1] : "";
        const next = i + 1 < len ? text[i + 1] : "";
        const wordChar = /[A-Za-z0-9]/;
        const okStart = next && !/\s/.test(next) && next !== ch && !(ch === "_" && wordChar.test(prev));
        if (okStart) {
          const end = findSingleClosing(text, ch, i + 1);
          if (end !== -1) {
            flush();
            const em = document.createElement("em");
            appendInline(em, text.slice(i + 1, end), depth + 1, mode);
            parent.append(em);
            i = end + 1;
            continue;
          }
        }
      }

      buffer += ch;
      i++;
    }
    flush();
  }

  function findClosing(text, delim, start, wordBoundary) {
    if (start >= text.length || /\s/.test(text[start])) return -1;
    let pos = start;
    while (pos < text.length) {
      const idx = text.indexOf(delim, pos);
      if (idx === -1) return -1;
      if (idx > start && !/\s/.test(text[idx - 1]) && text[idx - 1] !== "\\") {
        if (!wordBoundary || idx + delim.length >= text.length || !/[A-Za-z0-9]/.test(text[idx + delim.length])) {
          return idx;
        }
      }
      pos = idx + 1;
    }
    return -1;
  }

  function findSingleClosing(text, ch, start) {
    const wordChar = /[A-Za-z0-9]/;
    let pos = start;
    while (pos < text.length) {
      const idx = text.indexOf(ch, pos);
      if (idx === -1) return -1;
      const before = text[idx - 1];
      const after = idx + 1 < text.length ? text[idx + 1] : "";
      if (idx > start && before !== "\\" && !/\s/.test(before) && before !== ch && after !== ch) {
        if (ch !== "_" || !wordChar.test(after)) return idx;
      }
      pos = idx + 1;
    }
    return -1;
  }

  function isFence(line) {
    return /^ {0,3}(`{3,}|~{3,})(.*)$/.exec(line);
  }

  function isHeading(line) {
    return /^ {0,3}(#{1,4})\s+(.+?)\s*#*\s*$/.exec(line);
  }

  function isHr(line) {
    return /^ {0,3}(?:(\*\s*){3,}|(-\s*){3,}|(_\s*){3,})$/.test(line.trim());
  }

  function isBlockquote(line) {
    return /^ {0,3}>\s?(.*)$/.exec(line);
  }

  function blockMath(lines, start) {
    const first = lines[start].trim();
    const delimiter = first.startsWith("$$") ? "$$" : first.startsWith("\\[") ? "\\[" : null;
    if (!delimiter) return null;
    const close = delimiter === "$$" ? "$$" : "\\]";
    const opening = first.slice(delimiter.length);
    const sameLine = opening.lastIndexOf(close);
    if (sameLine >= 0) {
      return {source: opening.slice(0, sameLine), next: start + 1};
    }
    const body = [opening];
    let i = start + 1;
    while (i < lines.length) {
      const end = lines[i].indexOf(close);
      if (end >= 0) {
        body.push(lines[i].slice(0, end));
        return {source: body.join("\n"), next: i + 1};
      }
      body.push(lines[i]);
      i++;
    }
    return {source: body.join("\n"), next: i};
  }

  function listMatch(line) {
    const ul = /^(\s*)([-*+])\s+(.*)$/.exec(line);
    if (ul) return {type: "ul", indent: ul[1].replace(/\t/g, "  ").length, text: ul[3]};
    const ol = /^(\s*)(\d+)[.)]\s+(.*)$/.exec(line);
    if (ol) return {type: "ol", indent: ol[1].replace(/\t/g, "  ").length, start: Number(ol[2]), text: ol[3]};
    return null;
  }

  function isTableDivider(line) {
    const trimmed = line.trim();
    if (!trimmed.includes("|") || !trimmed.includes("-")) return false;
    const cells = splitTableRow(trimmed);
    return cells.length > 0 && cells.every(cell => /^:?-{3,}:?$/.test(cell.trim()));
  }

  function splitTableRow(line) {
    let trimmed = line.trim();
    if (trimmed.startsWith("|")) trimmed = trimmed.slice(1);
    if (trimmed.endsWith("|")) trimmed = trimmed.slice(0, -1);
    return trimmed.split("|").map(cell => cell.trim());
  }

  function tableAlignments(dividerLine) {
    return splitTableRow(dividerLine).map(cell => {
      const left = cell.startsWith(":");
      const right = cell.endsWith(":");
      if (left && right) return "center";
      if (right) return "right";
      return "left";
    });
  }

  function fallbackCopyText(text) {
    if (!document.body?.appendChild || typeof document.execCommand !== "function") return false;
    const area = document.createElement("textarea");
    area.value = text;
    area.setAttribute("readonly", "");
    area.style.position = "fixed";
    area.style.opacity = "0";
    area.style.pointerEvents = "none";
    document.body.appendChild(area);
    try {
      area.select();
      return Boolean(document.execCommand("copy"));
    } catch (_) {
      return false;
    } finally {
      area.remove();
    }
  }

  async function copyText(text) {
    const value = String(text ?? "");
    if (typeof window.fireflyCopyText === "function") {
      try {
        if (await window.fireflyCopyText(value)) return true;
      } catch (_) {}
    }
    if (typeof navigator !== "undefined" && navigator.clipboard?.writeText) {
      try {
        await navigator.clipboard.writeText(value);
        return true;
      } catch (_) {}
    }
    return fallbackCopyText(value);
  }

  function createCodeBlock(language, content) {
    const wrapper = document.createElement("div");
    wrapper.className = "md-code-block";

    const header = document.createElement("div");
    header.className = "md-code-header";
    const lang = document.createElement("span");
    lang.className = "md-code-lang";
    lang.textContent = language || "代码";

    const copy = document.createElement("button");
    copy.type = "button";
    copy.className = "md-code-copy";
    copy.textContent = "复制";
    let resetTimer = null;
    copy.onclick = () => {
      copyText(content).then(ok => {
        if (!ok) return;
        copy.textContent = "已复制";
        if (resetTimer) clearTimeout(resetTimer);
        resetTimer = setTimeout(() => {
          copy.textContent = "复制";
          resetTimer = null;
        }, 1400);
      });
    };

    header.append(lang, copy);
    const pre = document.createElement("pre");
    const code = document.createElement("code");
    code.textContent = content;
    pre.append(code);
    wrapper.append(header, pre);
    return wrapper;
  }

  function appendMultilineInline(parent, lines) {
    lines.forEach((line, index) => {
      if (index > 0) parent.append(document.createElement("br"));
      appendInline(parent, line);
    });
  }

  function parseList(lines, startIndex) {
    const first = listMatch(lines[startIndex]);
    const rootList = document.createElement(first.type);
    rootList.className = first.type === "ul" ? "md-list md-ul" : "md-list md-ol";
    if (first.type === "ol" && first.start !== 1) rootList.start = first.start;

    const stack = [{list: rootList, indent: first.indent, type: first.type}];
    let i = startIndex;

    while (i < lines.length) {
      const raw = lines[i];
      if (!raw.trim()) {
        // Peek ahead: keep list alive only if next non-empty line is a list item
        let next = i + 1;
        while (next < lines.length && !lines[next].trim()) next++;
        if (next < lines.length && listMatch(lines[next])) {
          i = next;
          continue;
        }
        break;
      }

      const match = listMatch(raw);
      if (!match) {
        // Continuation line indented under the current item
        const lead = raw.match(/^(\s+)/);
        if (lead && lead[1].replace(/\t/g, "  ").length >= stack[stack.length - 1].indent + 2 && !isFence(raw)) {
          const lastLi = stack[stack.length - 1].list.lastElementChild;
          if (lastLi) {
            lastLi.append(document.createElement("br"));
            appendInline(lastLi, raw.trim());
            i++;
            continue;
          }
        }
        break;
      }

      while (stack.length > 1 && match.indent < stack[stack.length - 1].indent) {
        stack.pop();
      }
      const top = stack[stack.length - 1];
      if (match.indent > top.indent && top.list.lastElementChild) {
        const nested = document.createElement(match.type);
        nested.className = match.type === "ul" ? "md-list md-ul" : "md-list md-ol";
        if (match.type === "ol" && match.start !== 1) nested.start = match.start;
        top.list.lastElementChild.append(nested);
        stack.push({list: nested, indent: match.indent, type: match.type});
      } else if (match.type !== top.type && stack.length === 1) {
        break;
      }

      const li = document.createElement("li");
      const task = /^\[([ xX])\]\s+(.*)$/.exec(match.text);
      if (task) {
        li.className = "md-task-item";
        const label = document.createElement("label");
        label.className = "md-task-label";
        const checkbox = document.createElement("input");
        checkbox.type = "checkbox";
        checkbox.checked = task[1].toLowerCase() === "x";
        const copy = document.createElement("span");
        appendInline(copy, task[2]);
        label.append(checkbox, copy);
        li.append(label);
      } else {
        appendInline(li, match.text);
      }
      stack[stack.length - 1].list.append(li);
      i++;
    }

    return {node: rootList, next: i};
  }

  function renderBlocks(container, markdown, widgets = new Map()) {
    const lines = String(markdown || "").replace(/\r\n?/g, "\n").split("\n");
    let i = 0;

    while (i < lines.length) {
      const line = lines[i];
      if (!line.trim()) {
        i++;
        continue;
      }

      const standaloneFigure = isStandaloneFigure(line);
      if (standaloneFigure) {
        const figure = document.createElement("figure");
        figure.className = "md-figure";
        const img = figureImage(standaloneFigure[1], FIGURE_URL.exec(standaloneFigure[2]));
        const caption = document.createElement("figcaption");
        caption.className = "md-figure-caption";
        caption.textContent = img.alt;
        figure.append(img, caption);
        container.append(figure);
        i++;
        continue;
      }

      // Block math is handled before paragraph collection so it stays a block.
      const formula = blockMath(lines, i);
      if (formula) {
        container.append(mathNode(formula.source, true));
        i = formula.next;
        continue;
      }

      // Fenced code block
      const fence = isFence(line);
      if (fence) {
        const marker = fence[1][0];
        const minLen = fence[1].length;
        const lang = fence[2].trim().split(/\s+/)[0] || "";
        const body = [];
        let closed = false;
        i++;
        while (i < lines.length) {
          const close = new RegExp(`^ {0,3}${marker}{${minLen},}\\s*$`);
          if (close.test(lines[i])) {
            closed = true;
            i++;
            break;
          }
          body.push(lines[i]);
          i++;
        }
        const raw = body.join("\n");
        let widget = null;
        if (lang.toLowerCase() === "firefly-ui") {
          widget = closed
            ? widgets.get(raw)?.shift() || window.fireflyUI?.renderBlock?.(raw)
            : window.fireflyUI?.renderStreamingPlaceholder?.(raw);
        }
        container.append(widget || createCodeBlock(lang, raw));
        continue;
      }

      // Heading
      const heading = isHeading(line);
      if (heading) {
        const level = Math.min(4, Math.max(1, heading[1].length));
        const h = document.createElement(`h${level}`);
        h.className = `md-h${level}`;
        appendInline(h, heading[2]);
        container.append(h);
        i++;
        continue;
      }

      // Horizontal rule
      if (isHr(line)) {
        const hr = document.createElement("hr");
        hr.className = "md-hr";
        container.append(hr);
        i++;
        continue;
      }

      // Blockquote
      if (isBlockquote(line)) {
        const quoteLines = [];
        while (i < lines.length) {
          const qm = isBlockquote(lines[i]);
          if (!qm) break;
          quoteLines.push(qm[1]);
          i++;
        }
        const alert = /^\[!(NOTE|TIP|IMPORTANT|WARNING|CAUTION)\]\s*(.*)$/i.exec(quoteLines[0]);
        if (alert && window.fireflyUI?.renderCallout) {
          const body = document.createElement("div");
          body.className = "ff-callout-content";
          renderBlocks(body, quoteLines.slice(1).join("\n"), widgets);
          container.append(window.fireflyUI.renderCallout({
            variant: alert[1].toLowerCase(),
            title: alert[2],
            contentNode: body,
          }));
          continue;
        }
        const bq = document.createElement("blockquote");
        bq.className = "md-quote";
        renderBlocks(bq, quoteLines.join("\n"), widgets);
        container.append(bq);
        continue;
      }

      // Table
      if (line.includes("|") && i + 1 < lines.length && isTableDivider(lines[i + 1])) {
        const headers = splitTableRow(line);
        const aligns = tableAlignments(lines[i + 1]);
        i += 2;
        const wrap = document.createElement("div");
        wrap.className = "md-table-wrap";
        const table = document.createElement("table");
        table.className = "md-table";
        const thead = document.createElement("thead");
        const headRow = document.createElement("tr");
        headers.forEach((cell, idx) => {
          const th = document.createElement("th");
          if (aligns[idx] && aligns[idx] !== "left") th.classList.add(`md-align-${aligns[idx]}`);
          appendInline(th, cell);
          headRow.append(th);
        });
        thead.append(headRow);
        const tbody = document.createElement("tbody");
        while (i < lines.length && lines[i].trim() && lines[i].includes("|")) {
          const cells = splitTableRow(lines[i]);
          const tr = document.createElement("tr");
          for (let idx = 0; idx < headers.length; idx++) {
            const td = document.createElement("td");
            if (aligns[idx] && aligns[idx] !== "left") td.classList.add(`md-align-${aligns[idx]}`);
            appendInline(td, cells[idx] || "");
            tr.append(td);
          }
          tbody.append(tr);
          i++;
        }
        table.append(thead, tbody);
        wrap.append(table);
        container.append(wrap);
        continue;
      }

      // List
      if (listMatch(line)) {
        const parsed = parseList(lines, i);
        container.append(parsed.node);
        i = parsed.next;
        continue;
      }

      // Paragraph
      const paraLines = [line];
      i++;
      while (i < lines.length) {
        const next = lines[i];
        if (!next.trim() || blockMath(lines, i) || isFence(next) || isHeading(next) || isHr(next) || isBlockquote(next) || listMatch(next)) {
          break;
        }
        if (isStandaloneFigure(next)) {
          break;
        }
        if (next.includes("|") && i + 1 < lines.length && isTableDivider(lines[i + 1])) {
          break;
        }
        paraLines.push(next);
        i++;
      }
      const p = document.createElement("p");
      p.className = "md-p";
      appendMultilineInline(p, paraLines);
      container.append(p);
    }
  }

  function splitTopLevelBlocks(markdown) {
    const lines = String(markdown || "").replace(/\r\n?/g, "\n").split("\n");
    const blocks = [];
    let i = 0;
    const add = (start, end, kind, closed = true) => {
      blocks.push({kind, source: lines.slice(start, end).join("\n"), closed});
    };
    while (i < lines.length) {
      if (!lines[i].trim()) { i++; continue; }
      const start = i;
      if (isStandaloneFigure(lines[i])) {
        i++;
        add(start, i, "figure");
        continue;
      }
      const formula = blockMath(lines, i);
      if (formula) {
        const openingDelimiter = lines[start].trim().startsWith("$$") ? "$$" : "\\[";
        const delimiter = openingDelimiter === "$$" ? "$$" : "\\]";
        const closed = formula.next > start + 1
          ? lines.slice(start + 1, formula.next).some(line => line.includes(delimiter))
          : lines[start].trim().slice(openingDelimiter.length).includes(delimiter);
        i = formula.next;
        add(start, i, "math", closed);
        continue;
      }
      const fence = isFence(lines[i]);
      if (fence) {
        const marker = fence[1][0], minLen = fence[1].length;
        i++;
        let closed = false;
        while (i < lines.length) {
          if (new RegExp(`^ {0,3}${marker}{${minLen},}\\s*$`).test(lines[i])) {
            closed = true;
            i++;
            break;
          }
          i++;
        }
        add(start, i, "fence", closed);
        continue;
      }
      if (isHeading(lines[i])) {
        i++;
        add(start, i, "heading");
        continue;
      }
      if (isHr(lines[i])) {
        i++;
        add(start, i, "hr");
        continue;
      }
      if (isBlockquote(lines[i])) {
        while (i < lines.length && isBlockquote(lines[i])) i++;
        add(start, i, "blockquote");
        continue;
      }
      if (lines[i].includes("|") && i + 1 < lines.length && isTableDivider(lines[i + 1])) {
        i += 2;
        while (i < lines.length && lines[i].trim() && lines[i].includes("|")) i++;
        add(start, i, "table");
        continue;
      }
      if (listMatch(lines[i])) {
        const parsed = parseList(lines, i);
        i = parsed.next;
        add(start, i, "list", i < lines.length);
        continue;
      }
      i++;
      while (i < lines.length) {
        const next = lines[i];
        if (!next.trim() || blockMath(lines, i) || isFence(next) || isHeading(next) ||
            isHr(next) || isBlockquote(next) || listMatch(next) || isStandaloneFigure(next)) break;
        if (next.includes("|") && i + 1 < lines.length && isTableDivider(lines[i + 1])) break;
        i++;
      }
      add(start, i, "paragraph", i < lines.length);
    }
    return blocks;
  }

  function renderBlockSpec(spec, widgets) {
    const fragment = document.createDocumentFragment();
    renderBlocks(fragment, spec.source, widgets);
    return fragment.firstElementChild || fragment.firstChild || fragment.children?.[0] || null;
  }

  const streamingBlocks = new WeakMap();
  function renderStreaming(element, source) {
    const text = String(source || "");
    if (!text) {
      element.dataset.mdSource = text;
      element.classList.add("md-content");
      element.replaceChildren();
      streamingBlocks.delete(element);
      return;
    }
    if (element.dataset.mdSource === text && element.classList.contains("md-content")) {
      window.fireflyHydrateFigures?.(element);
      return;
    }
    element.dataset.mdSource = text;
    element.classList.add("md-content");
    const blocks = splitTopLevelBlocks(text);
    const cached = streamingBlocks.get(element) || [];
    let common = 0;
    while (common < cached.length && common < blocks.length) {
      const entry = cached[common];
      const node = element.children?.[common];
      const attached = !("parentNode" in entry.node) || entry.node.parentNode === element;
      if (!attached || node !== entry.node || entry.kind !== blocks[common].kind ||
          entry.source !== blocks[common].source || entry.closed !== blocks[common].closed) break;
      common++;
    }

    const widgets = new Map();
    for (let i = common; i < cached.length; i++) {
      const tailNode = cached[i].node;
      const tailWidgets = [
        ...(tailNode?.matches?.(".ff-ui-block") ? [tailNode] : []),
        ...(tailNode?.querySelectorAll?.(".ff-ui-block") || []),
      ];
      tailWidgets.forEach(node => {
        const raw = node.dataset.uiSource;
        if (!widgets.has(raw)) widgets.set(raw, []);
        widgets.get(raw).push(node);
      });
    }
    const keptNodes = cached.slice(0, common).map(entry => entry.node);
    const newEntries = blocks.slice(common).map(spec => ({
      ...spec,
      node: renderBlockSpec(spec, widgets),
    })).filter(entry => entry.node);
    if (typeof element.removeChild === "function") {
      while (element.children.length > common) element.removeChild(element.children[common]);
      newEntries.forEach(entry => element.append(entry.node));
    } else {
      element.replaceChildren(...keptNodes, ...newEntries.map(entry => entry.node));
    }
    streamingBlocks.set(element, blocks.slice(0, common).map((spec, index) => ({
      ...spec, node: keptNodes[index],
    })).concat(newEntries));
    newEntries.forEach(entry => window.fireflyHydrateFigures?.(entry.node));
    window.fireflyHydrateFigures?.(element);
  }

  function renderMarkdown(element, source) {
    renderStreaming(element, source);
  }

  // User messages and library questions stay pre-wrapped, including literal fences.
  function renderReferences(element) {
    const text = element.textContent;
    if (!/(?:https?:\/\/|10\.\d{4,9}\/|\b(?:IF|[SE]?SCI|JCR|AHCI)|中科院|新锐)/i.test(text)) return;
    const fragment = document.createDocumentFragment();
    let fence;
    for (const line of text.split(/(?<=\n)/)) {
      const marker = isFence(line.trimEnd())?.[1];
      if (fence || marker) {
        fragment.append(document.createTextNode(line));
        if (!fence) fence = new RegExp(`^ {0,3}${marker[0]}{${marker.length},}\\s*$`);
        else if (fence.test(line)) fence = null;
      } else {
        appendInline(fragment, line, 0, "plain");
      }
    }
    element.replaceChildren(fragment);
  }

  window.fireflyMarkdown = {render: renderMarkdown, renderStreaming, renderReferences, referenceLink};
})();
