// Reads advertised dollar amounts out of a captured page. Every value is what the page printed:
// a cadence, unit or bedroom count the page did not state next to the amount stays null.
import {hashBytes} from './capture.mjs';

export const priceParser = 2;
const factLimit = 300;

const entities = {amp: '&', nbsp: ' ', '#160': ' ', '#36': '$', dollar: '$', ndash: '-', mdash: '-', '#8211': '-', '#8212': '-',
  '#038': '&', '#38': '&', '#x24': '$', '#xa0': ' ', '#x2013': '-', quot: '"', '#39': "'", '#x27': "'", middot: '·', bull: '·'};

export function visibleText(source) {
  return source
    .replace(/<(script|style|noscript|svg|template)\b[^>]*>[\s\S]*?<\/\1\s*>/gi, ' ')
    .replace(/<!--[\s\S]*?-->/g, ' ')
    .replace(/<[^>]*>/g, ' ')
    .replace(/&(#?\w{2,8});/g, (match, name) => entities[name.toLowerCase()] ?? ' ')
    .replace(/\\[nrt]/g, ' ')
    .replace(/[\u2010-\u2015]/g, '-')
    .replace(/\s+/g, ' ')
    .trim();
}

const amount = String.raw`\$\s?(\d{1,3}(?:,\d{3})+|\d{1,7})(\.\d{2})?(?![\d,]*\d)`;
const pricePattern = new RegExp(`${amount}(?:\\s?(?:-|to)\\s?\\$?\\s?(\\d{1,3}(?:,\\d{3})+|\\d{2,7})(\\.\\d{2})?(?![\\d,]*\\d))?`, 'gi');
const number = (whole, cents) => Number(whole.replaceAll(',', '') + (cents ?? ''));

const cadences = [
  ['month', /^\s*\+?\*?\s*(?:rent\s*)?\/?\s*(?:per|a|each|every)?\s*(?:mo\b|mth\b|month)|^\s*\+?\s*monthly/i],
  ['installment', /^\s*\+?\*?\s*(?:\/|per|a|each)?\s*(?:installments?|payments?)\b/i],
  ['semester', /^\s*\+?\*?\s*(?:\/|per|a|each)\s*semester/i],
  ['academic_year', /^\s*\+?\*?\s*(?:\/|per|for the|an?)\s*(?:academic|school) year/i],
  ['year', /^\s*\+?\*?\s*(?:\/|per|a|each)\s*(?:year|yr)\b/i],
  ['week', /^\s*\+?\*?\s*(?:\/|per|a|each)\s*(?:week|wk)\b/i],
  ['day', /^\s*\+?\*?\s*(?:\/|per|a|each)\s*(?:day|night)\b/i],
];
const kinds = [
  ['offer', /\b(?:off|sav(?:e|ings)|gift cards?|win|earn|refer\w*|bonus|waived?|voucher|credit|scholarship|giveaway|cash ?back|look (?:&|and) lease|first month)\b/gi],
  ['deposit', /\bdeposits?\b/gi],
  ['fee', /\b(?:fees?|charges?|fined?|penalt\w+|insurance|per person over|application|admin\w*|transfers?)\b/gi],
  ['pet', /\b(?:pets?|dogs?|cats?)\b/gi],
  ['parking', /\b(?:parking|garage|carport)\b/gi],
  ['utility', /\b(?:utilit\w+|water|sewer|sewage|electric\w*|trash|internet|wi-?fi|cable|pest|gas)\b/gi],
  ['income', /\b(?:income|earning|salary|limits?|coverage|liability)\b/gi],
  ['rent', /\b(?:rents?|rental|rates?|starting (?:at|from)|from|as low as|bed(?:room)?s?|baths?|studio|\d ?br|\d ?x ?\d|base price|price|sq\.? ?ft|leases?|installments?)\b/gi],
];

function kindOf(before, after) {
  const following = after.slice(0, 26);
  if (/^\s*(?:off\b|first month|\d+(?:st|nd|rd|th) mon|(?:in )?(?:monthly )?rent credit|gift card|flight voucher|bonus|credit|cash|scholarship|savings)/i.test(following)) return 'offer';
  if (/^\s*\/?\s*(?:per occurrence|prepayment|[\w-]+ (?:[\w-]+ )?stipend)/i.test(following)) return 'fee';
  if (/\bfirst month\W?\s?s?\s+rent\b[^$]{0,16}$/i.test(before)) return 'offer';
  if (/\b(?:additional|extra|add'?l)\s*$/i.test(before)) return 'fee';
  if (/\bdeposit for\b[^$]{0,40}\bis\s*$/i.test(before)) return 'deposit';
  const direct = following.match(/^\s*(?:non-?refundable|refundable|additional|initial|one-?time|monthly|annual|per (?:pet|person|applicant))?\s*(?:non-?refundable)?\s*(pet|admin\w*|application|deposit|security deposit|parking|utility|trash|amenity|holding|late)?\s*(fees?|deposit|rent)\b(?!\s*(?:credit|off))/i);
  // After "Security Deposit: $500" the next words label the next amount.
  if (direct && !/:\s*$/.test(before)) {
    const label = (direct[1] ?? '').toLowerCase();
    if (label === 'pet') return 'pet';
    if (/deposit/i.test(direct[0])) return 'deposit';
    if (/rent$/i.test(direct[0]) && !label) return 'rent';
    return label === 'parking' || label === 'utility' ? label : 'fee';
  }
  let best = null;
  for (const [kind, pattern] of kinds) {
    for (const match of before.matchAll(pattern)) {
      const end = match.index + match[0].length;
      if (!best || end > best.end) best = {kind, end, word: match[0].toLowerCase()};
    }
  }
  if (best?.kind === 'parking' && /^\s*\/\s?bed\b/i.test(following)) return 'rent';
  if (best?.kind === 'rent' && /\bpet\s+rent\b[^$]*$/i.test(before)) return 'pet';
  if (best?.kind === 'rent' && /(?:deposits?|fees?|parking|utilit\w+)\W{0,3}(?:rate|price|from|starting (?:at|from))\W*$/i.test(before)) {
    return /parking/i.test(before.slice(-40)) ? 'parking' : 'fee';
  }
  return best?.kind ?? 'other';
}

function bedroomsOf(before, after) {
  // Listing cards that print the rent first put the unit's bedrooms right after it.
  const following = after.match(/^\s*(?:square feet\s[\d,]+\s*)?bed\s?\/\s?bath\s+(?:(\d)\s?bd|(studio))/i);
  if (following) return following[2] ? 0 : Number(following[1]);
  // A range such as "1 - 3 bed" does not say which unit the amount belongs to.
  if (/(?:\d|studio)\+?\s?-\s?\d\+?\s?(?:bed(?:room)?s?|br|bd)\b[^$]*$/i.test(before)) return null;
  const matches = [...before.matchAll(/\bstudio\b|\b(\d)\s?(?:-\s?)?(?:bed(?:room)?s?|br|bd)\b|\b(\d)\s?x\s?\d(?:\.5)?\b|\bbed(?:room)?s?\s?:?\s(\d)\b/gi)];
  const last = matches.at(-1);
  if (!last) return null;
  return /studio/i.test(last[0]) ? 0 : Number(last[1] ?? last[2] ?? last[3]);
}

// Whether the page called the amount the base rent or the total with required fees.
function basisOf(before, after) {
  if (/\btotal (?:monthly )?(?:leasing )?(?:rent|price)(?: from| starting at)?\W*$/i.test(before)) return 'total';
  const isBase = /\bbase (?:rent|price)(?: from| starting at)?\W*$/i.test(before) ||
    /^\W*(?:(?:\/|per)?\s?(?:mo|month|installment)\W*)?base rent\b(?!\W*\$)/i.test(after);
  return isBase ? 'base' : null;
}

const plausible = {month: [300, 20_000], installment: [300, 20_000], semester: [800, 30_000],
  academic_year: [1500, 60_000], year: [1500, 200_000]};

export const publicRent = ({kind, min, max, cadence, per, bedrooms, basis}) => kind === 'rent' ? [{min, max, cadence, per, bedrooms, basis}] : [];

// Search filters print a rising run of round amounts, such as "No Min. $500 $600 $700 $800".
function filterAmounts(text, matches) {
  const found = new Set();
  let run = [];
  const close = () => {
    if (run.length >= 4) for (const match of run) found.add(match);
    run = [];
  };
  for (const match of matches) {
    const last = run.at(-1);
    const isRound = match[3] === undefined && !match[2] && number(match[1]) % 50 === 0;
    if (last && !(isRound && number(match[1]) > number(last[1]) &&
      /^[\s+|]*$/.test(text.slice(last.index + last[0].length, match.index)))) close();
    if (isRound) run.push(match);
  }
  close();
  return found;
}

const streetAddress = /\b(\d{2,6}) (?:[NSEW]\.? |North |South |East |West )?([A-Z0-9][\w.']*)(?: [A-Z][\w.']*){0,3}? (?:St|Street|Ave|Avenue|Dr|Drive|Rd|Road|Blvd|Boulevard|Ln|Lane|Ct|Court|Pkwy|Parkway|Way|Pl|Place|Cir|Circle|Trl|Trail|Loop|Hwy)\b/g;
const countAddresses = text => new Set([...text.matchAll(streetAddress)].map(match => (match[1] + ' ' + match[2]).toLowerCase())).size;

// A page with many addresses and many rents lists other properties beside the one it was enrolled for.
export const listsSeveral = (addresses, rents) => addresses >= 5 && rents >= 6;

export function extractPrices(source) {
  const text = visibleText(source);
  const matches = [...text.matchAll(pricePattern)];
  const filters = filterAmounts(text, matches);
  const facts = new Map();
  const amounts = new Set();
  let previousEnd = 0;
  for (const match of matches) {
    const low = number(match[1], match[2]);
    const upper = match[3] === undefined ? null : number(match[3], match[4]);
    const high = upper !== null && upper >= low ? upper : null;
    const end = match.index + match[0].length;
    const before = text.slice(Math.max(previousEnd, match.index - 90), match.index);
    const after = text.slice(end, end + 48);
    previousEnd = end;
    amounts.add(high === null ? String(low) : low + '-' + high);
    let cadence = cadences.find(([, pattern]) => pattern.test(after))?.[0] ?? null;
    if (!cadence && /(?:monthly (?:leasing |base )?(?:rent|rate|installment|price|total)s?|rent\s?\/\s?month|per month)\W{0,4}(?:from|starting at)?\W*$/i.test(before)) cadence = 'month';
    let kind = kindOf(before, after);
    if (filters.has(match) || /\b(?:under|below|over|above|up to|less than|more than)\s*$/i.test(before)) kind = 'other';
    else if (kind === 'other' && ['month', 'installment'].includes(cadence)) kind = 'rent';
    const range = plausible[cadence ?? 'month'];
    if (kind === 'rent' && range && (low < range[0] || (high ?? low) > range[1])) kind = 'other';
    const unit = after.match(/^[^$]{0,24}?(?:\bper\s|\/\s?)(person|bed(?:room)?|room|unit|apartment)\b/i)?.[1]?.toLowerCase() ?? null;
    const fact = {kind, min: low, max: high, cadence, per: unit === 'bedroom' ? 'bed' : unit,
      bedrooms: kind === 'rent' ? bedroomsOf(before, after) : null,
      basis: kind === 'rent' ? basisOf(before, after) : null};
    const key = JSON.stringify(fact);
    const seen = facts.get(key);
    if (seen) seen.count++;
    else if (facts.size < factLimit) {
      facts.set(key, {...fact, count: 1, text: (before.slice(-60) + match[0] + after.slice(0, 30)).trim()});
    }
  }
  // Pages that draw their prices with scripts still need a change signal, so their page data counts here.
  if (!amounts.size) {
    for (const match of source.matchAll(/"[^"]{0,24}(?:price|rent)[^"]{0,16}"\s*:\s*"?\$?(\d{3,5}(?:\.\d+)?)/gi)) amounts.add('data:' + Number(match[1]));
  }
  return {facts: [...facts.values()], signature: [...amounts].sort().join('|'), addresses: countAddresses(text)};
}

const readableType = type => !type || /json|html|text|xml/i.test(type);

// The signature changes only when the amounts on the page change. Files without readable text change with their bytes.
export async function readPrices(result) {
  const text = readableType(result.contentType) ? new TextDecoder().decode(result.bytes) : '';
  const isText = text && !text.startsWith('%PDF');
  const {facts, signature, addresses} = isText ? extractPrices(text) : {facts: [], signature: 'bytes:' + result.bodyHash, addresses: 0};
  return {facts, addresses, signature: await hashBytes(new TextEncoder().encode(signature))};
}
