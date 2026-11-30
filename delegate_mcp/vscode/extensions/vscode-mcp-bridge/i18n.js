const fs = require("fs");
const path = require("path");
const vscode = require("vscode");

const LOCALES_DIR = path.join(__dirname, "locales");
const FALLBACK_LANG = "en";

const _cache = {};
let _activeLang = null;

function normalizeLang(raw) {
  if (!raw) return null;
  const code = String(raw).trim().replace(/-/g, "_").split(".")[0].split("_")[0].toLowerCase();
  return code || null;
}

function loadLocaleFile(lang) {
  if (_cache[lang]) return _cache[lang];
  const file = path.join(LOCALES_DIR, `${lang}.json`);
  let data = {};
  try {
    data = JSON.parse(fs.readFileSync(file, "utf-8"));
  } catch (_) {
    data = {};
  }
  _cache[lang] = data;
  return data;
}

function lookup(data, key) {
  let node = data;
  for (const part of key.split(".")) {
    if (typeof node !== "object" || node === null || !Object.prototype.hasOwnProperty.call(node, part)) {
      return null;
    }
    node = node[part];
  }
  return typeof node === "string" ? node : null;
}

function initI18n(configuredLang) {
  const envLang = normalizeLang(process.env.DELEGATOR_LANG);
  const cfgLang = normalizeLang(configuredLang);
  const sysLang = normalizeLang(vscode.env.language);

  for (const candidate of [envLang, cfgLang, sysLang, FALLBACK_LANG]) {
    if (candidate && fs.existsSync(path.join(LOCALES_DIR, `${candidate}.json`))) {
      _activeLang = candidate;
      return candidate;
    }
  }

  _activeLang = FALLBACK_LANG;
  return FALLBACK_LANG;
}

function getLang() {
  return _activeLang || initI18n();
}

function t(key, kwargs = {}) {
  const lang = getLang();
  let template = lookup(loadLocaleFile(lang), key);
  if (template === null && lang !== FALLBACK_LANG) {
    template = lookup(loadLocaleFile(FALLBACK_LANG), key);
  }
  if (template === null) return key;

  return template.replace(/\{(\w+)\}/g, (match, name) =>
    Object.prototype.hasOwnProperty.call(kwargs, name) ? String(kwargs[name]) : match,
  );
}

module.exports = { initI18n, getLang, t };
