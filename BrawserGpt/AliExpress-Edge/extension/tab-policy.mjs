export const marketOrigin = 'https://aliexpress.ru';
const productPath = /^\/item\/(?:1_)?\d+\.html$/;

export function pageKind(url, title = '') {
  if (/пройдите проверку|captcha|verify you are human/i.test(title)) return 'captcha';
  try {
    const uri = new URL(url);
    if (uri.origin !== marketOrigin || uri.username || uri.password) return 'external';
    if (/_____tmd_____|captcha/i.test(uri.pathname)) return 'captcha';
    if (/^\/(?:login|account|passport|auth|checkout|payment|order)(?:[/.]|$)/i.test(uri.pathname)) return 'manual';
    if (productPath.test(uri.pathname)) return 'product';
    if (uri.pathname === '/cart') return 'cart';
    if (uri.pathname === '/wholesale') return 'search';
    if (uri.pathname === '/') return 'home';
    return 'other';
  } catch {
    return 'external';
  }
}

export function assertUsable(kind) {
  if (kind === 'captcha') throw Error('AliExpress показал CAPTCHA. Пройдите проверку вручную в закреплённой вкладке.');
  if (kind === 'manual') throw Error('Вход и оформление выполняются вручную. Затем вернитесь к каталогу или корзине.');
  if (kind === 'external') throw Error('Закреплённая вкладка ушла с AliExpress.ru. Вернитесь на сайт вручную.');
  if (kind === 'other') throw Error('Вернитесь на главную AliExpress, в поиск, карточку или корзину.');
}

export function navigationTarget(value) {
  const uri = new URL(value);
  const kind = pageKind(uri.href);
  if (uri.hash || !['home', 'cart', 'search', 'product'].includes(kind)) {
    throw Error('Можно открыть только каталог, поиск, карточку или корзину AliExpress.ru.');
  }
  if (kind === 'search') {
    const query = uri.searchParams.get('SearchText');
    if (uri.searchParams.size !== 1 || !query?.trim() || query.length > 160) throw Error('Недопустимый запрос поиска.');
  } else if (uri.search) {
    throw Error('Ожидается адрес карточки или корзины без параметров.');
  }
  return uri.href;
}

export function isSamePage(current, target) {
  const a = new URL(current), b = new URL(target);
  return a.origin === b.origin && a.pathname === b.pathname &&
    (a.pathname !== '/wholesale' || a.searchParams.get('SearchText') === b.searchParams.get('SearchText'));
}
