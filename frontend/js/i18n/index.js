import { EN_MESSAGES, SERVER_ZH_MESSAGES } from './translations.js';

const LANGUAGE_KEY = 'ajst-language';
const PLACEHOLDER_RE = /\$\{…\}|\{[^{}\n]+\}|%(?:\d+\$)?[+-]?(?:\d+|\*)?(?:\.\d+)?[a-zA-Z]/g;
const ATTRIBUTES = ['title', 'placeholder', 'aria-label', 'alt', 'data-tip', 'data-title', 'data-label'];
const patternCache = new WeakMap();

export function getLanguage() {
  try {
    const language = localStorage.getItem(LANGUAGE_KEY);
    if (language === 'zh' || language === 'en') return language;
  } catch {}
  return 'zh';
}

export function setLanguage(language) {
  if (language !== 'zh' && language !== 'en') return;
  if (language === getLanguage()) return;
  if (location.hash.startsWith('#/tools/digitizer') && window._dgzDirty) {
    if (!confirm('切换语言将刷新页面，抠图取数的未保存工作会丢失，继续？')) return;
  }
  try { localStorage.setItem(LANGUAGE_KEY, language); } catch {}
  document.documentElement.lang = language === 'en' ? 'en' : 'zh-CN';
  location.reload();
}

function escapeRegExp(value) {
  return value.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
}

function patternsFor(messages) {
  let patterns = patternCache.get(messages);
  if (patterns) return patterns;
  patterns = [];
  for (const [source, target] of Object.entries(messages)) {
    PLACEHOLDER_RE.lastIndex = 0;
    if (!PLACEHOLDER_RE.test(source)) continue;
    PLACEHOLDER_RE.lastIndex = 0;
    let expression = '^';
    let offset = 0;
    for (const match of source.matchAll(PLACEHOLDER_RE)) {
      expression += escapeRegExp(source.slice(offset, match.index)) + '(.*?)';
      offset = match.index + match[0].length;
    }
    expression += escapeRegExp(source.slice(offset)) + '$';
    patterns.push({ regex: new RegExp(expression), target });
  }
  patterns.sort((a, b) => b.regex.source.length - a.regex.source.length);
  patternCache.set(messages, patterns);
  return patterns;
}

function interpolate(target, values) {
  let index = 0;
  return target.replace(PLACEHOLDER_RE, () => values[index++] ?? '');
}

function translateWith(value, messages) {
  if (typeof value !== 'string' || !value) return value;
  const match = value.match(/^(\s*)([\s\S]*?)(\s*)$/);
  if (!match || !match[2]) return value;
  const core = match[2].replace(/\s+/g, ' ');
  if (Object.prototype.hasOwnProperty.call(messages, core)) {
    return match[1] + messages[core] + match[3];
  }
  for (const pattern of patternsFor(messages)) {
    const dynamic = core.match(pattern.regex);
    if (dynamic) return match[1] + interpolate(pattern.target, dynamic.slice(1)) + match[3];
  }
  return value;
}

export function translateText(value, language = getLanguage()) {
  return translateWith(value, language === 'en' ? EN_MESSAGES : SERVER_ZH_MESSAGES);
}

export const t = translateText;

function translateElementAttributes(element) {
  for (const attribute of ATTRIBUTES) {
    if (!element.hasAttribute(attribute)) continue;
    const value = element.getAttribute(attribute);
    const translated = translateText(value);
    if (translated !== value) element.setAttribute(attribute, translated);
  }
  if (element.hasAttribute('value') &&
      (element.matches('button') || element.matches('input[type="button"], input[type="submit"]'))) {
    const value = element.getAttribute('value');
    const translated = translateText(value);
    if (translated !== value) element.setAttribute('value', translated);
  }
}

function translateNode(node) {
  if (node.nodeType === Node.TEXT_NODE) {
    const translated = translateText(node.nodeValue);
    if (translated !== node.nodeValue) node.nodeValue = translated;
  } else if (node.nodeType === Node.ELEMENT_NODE) {
    translateElementAttributes(node);
  }
}

export function translateTree(root) {
  if (root.nodeType === Node.ELEMENT_NODE && root.matches('script, style')) return;
  translateNode(root);
  if (root.nodeType !== Node.ELEMENT_NODE && root.nodeType !== Node.DOCUMENT_NODE) return;
  const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT | NodeFilter.SHOW_ELEMENT);
  const nodes = [];
  while (walker.nextNode()) nodes.push(walker.currentNode);
  for (const node of nodes) {
    if (node.nodeType === Node.ELEMENT_NODE && node.matches('script, style')) continue;
    if (node.nodeType === Node.TEXT_NODE && node.parentElement?.closest('script, style')) continue;
    translateNode(node);
  }
}

function translateChartValue(value, seen = new WeakSet()) {
  if (typeof value === 'string') return translateText(value);
  if (!value || typeof value !== 'object') return value;
  if (seen.has(value)) return value;
  const prototype = Object.getPrototypeOf(value);
  if (!Array.isArray(value) && prototype !== Object.prototype && prototype !== null) return value;
  seen.add(value);
  if (Array.isArray(value)) {
    for (let i = 0; i < value.length; i++) value[i] = translateChartValue(value[i], seen);
  } else {
    for (const key of Object.keys(value)) value[key] = translateChartValue(value[key], seen);
  }
  return value;
}

function installChartTranslation() {
  if (typeof window.Chart === 'function' && !window.Chart.__ajstI18n) {
    const Chart = window.Chart;
    const proxy = new Proxy(Chart, {
      construct(target, args, newTarget) {
        if (args[1]) translateChartValue(args[1]);
        return Reflect.construct(target, args, newTarget);
      },
    });
    Object.defineProperty(proxy, '__ajstI18n', { value: true });
    window.Chart = proxy;
  }
  if (typeof window.CanvasRenderingContext2D === 'function') {
    for (const method of ['fillText', 'strokeText']) {
      const original = window.CanvasRenderingContext2D.prototype[method];
      if (original.__ajstI18n) continue;
      const wrapped = function (text, ...args) {
        return original.call(this, translateText(String(text)), ...args);
      };
      Object.defineProperty(wrapped, '__ajstI18n', { value: true });
      window.CanvasRenderingContext2D.prototype[method] = wrapped;
    }
  }
}

function installDialogTranslation() {
  for (const method of ['alert', 'confirm', 'prompt']) {
    const original = window[method];
    window[method] = function (message, ...args) {
      return original.call(this, translateText(String(message)), ...args);
    };
  }
}

function installObserver() {
  const observer = new MutationObserver(records => {
    for (const record of records) {
      if (record.type === 'characterData') {
        translateNode(record.target);
      } else if (record.type === 'attributes') {
        translateElementAttributes(record.target);
      } else {
        for (const node of record.addedNodes) {
          if (node.nodeType === Node.ELEMENT_NODE || node.nodeType === Node.TEXT_NODE) {
            translateTree(node);
          }
        }
      }
    }
  });
  observer.observe(document, {
    subtree: true,
    childList: true,
    characterData: true,
    attributes: true,
    attributeFilter: [...ATTRIBUTES, 'value'],
  });
}

document.documentElement.lang = getLanguage() === 'en' ? 'en' : 'zh-CN';
installDialogTranslation();
installChartTranslation();
translateTree(document);
installObserver();
