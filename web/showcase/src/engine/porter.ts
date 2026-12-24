/** The original Porter (1980) suffix-stripping stemmer, the same algorithm as Lucene's
 * `PorterStemFilter` and the OpenSearch `english` analyzer's `porter_stem` filter.
 * Pure function of one lower-case ASCII word; no state, no I/O. */

const C = "[^aeiou][^aeiouy]*";
const V = "[aeiouy][aeiou]*";
const MGR0 = new RegExp(`^(${C})?${V}${C}`); // m > 0
const MEQ1 = new RegExp(`^(${C})?${V}${C}(${V})?$`); // m = 1
const MGR1 = new RegExp(`^(${C})?${V}${C}${V}${C}`); // m > 1
const HAS_VOWEL = new RegExp(`^(${C})?[aeiouy]`);
const CVC = new RegExp(`^${C}[aeiouy][^aeiouwxy]$`);
const DOUBLE = /([^aeiouylsz])\1$/;

const STEP2: Readonly<Record<string, string>> = {
  ational: "ate", tional: "tion", enci: "ence", anci: "ance", izer: "ize", bli: "ble", alli: "al",
  entli: "ent", eli: "e", ousli: "ous", ization: "ize", ation: "ate", ator: "ate", alism: "al",
  iveness: "ive", fulness: "ful", ousness: "ous", aliti: "al", iviti: "ive", biliti: "ble", logi: "log",
};
const STEP3: Readonly<Record<string, string>> = {
  icate: "ic", ative: "", alize: "al", iciti: "ic", ical: "ic", ful: "", ness: "",
};
const STEP2_RE = new RegExp(`^(.+?)(${Object.keys(STEP2).join("|")})$`);
const STEP3_RE = new RegExp(`^(.+?)(${Object.keys(STEP3).join("|")})$`);
const STEP4_RE = /^(.+?)(al|ance|ence|er|ic|able|ible|ant|ement|ment|ent|ou|ism|ate|iti|ous|ive|ize)$/;
const STEP4_ION = /^(.+?)(s|t)(ion)$/;

export function porterStem(input: string): string {
  let w = input;
  if (w.length < 3) return w;
  const first = w[0];
  if (first === "y") w = "Y" + w.slice(1);

  // Step 1a
  if (/^(.+?)(ss|i)es$/.test(w)) w = w.replace(/^(.+?)(ss|i)es$/, "$1$2");
  else if (/^(.+?)([^s])s$/.test(w)) w = w.replace(/^(.+?)([^s])s$/, "$1$2");

  // Step 1b
  const eed = /^(.+?)eed$/.exec(w);
  if (eed) {
    if (MGR0.test(eed[1] ?? "")) w = w.slice(0, -1);
  } else {
    const ed = /^(.+?)(ed|ing)$/.exec(w);
    if (ed && HAS_VOWEL.test(ed[1] ?? "")) {
      w = ed[1] ?? w;
      if (/(at|bl|iz)$/.test(w)) w += "e";
      else if (DOUBLE.test(w)) w = w.slice(0, -1);
      else if (CVC.test(w)) w += "e";
    }
  }

  // Step 1c
  const y = /^(.+?)y$/.exec(w);
  if (y && HAS_VOWEL.test(y[1] ?? "")) w = `${y[1]}i`;

  // Step 2
  const s2 = STEP2_RE.exec(w);
  if (s2 && MGR0.test(s2[1] ?? "")) w = `${s2[1]}${STEP2[s2[2] ?? ""]}`;

  // Step 3
  const s3 = STEP3_RE.exec(w);
  if (s3 && MGR0.test(s3[1] ?? "")) w = `${s3[1]}${STEP3[s3[2] ?? ""]}`;

  // Step 4
  const s4 = STEP4_RE.exec(w);
  if (s4) {
    if (MGR1.test(s4[1] ?? "")) w = s4[1] ?? w;
  } else {
    const ion = STEP4_ION.exec(w);
    if (ion && MGR1.test(`${ion[1]}${ion[2]}`)) w = `${ion[1]}${ion[2]}`;
  }

  // Step 5
  const e = /^(.+?)e$/.exec(w);
  if (e) {
    const stem = e[1] ?? "";
    if (MGR1.test(stem) || (MEQ1.test(stem) && !CVC.test(stem))) w = stem;
  }
  if (/ll$/.test(w) && MGR1.test(w)) w = w.slice(0, -1);

  return first === "y" ? "y" + w.slice(1) : w;
}
