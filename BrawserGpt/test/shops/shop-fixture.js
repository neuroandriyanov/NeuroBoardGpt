const ali = location.hostname.startsWith('aliexpress.');
const productUrl = ali ? '/item/1001.html' : '/product/ne555p.html';
const name = ali ? 'Таймер NE555P DIP-8, 10 шт.' : 'NE555P, таймер DIP-8';
const price = ali ? '45 ₽' : '34 ₽';
const quantity = () => document.querySelector('input[type=number]');
const basket = () => JSON.parse(localStorage.getItem('basket') || '[]');
const selector = '<div class="Quantity"><button id="minus">−</button><input type="number" min="1" max="9999" value="1"><button id="plus">+</button></div>';
const options = '<div class="Sku"><button aria-pressed="false">DIP-8</button><button aria-pressed="false">SOIC-8</button></div>';
const offer = document.getElementById('offer');
if (offer) offer.innerHTML = '<a href="' + productUrl + '">' + name + '<br>' + price + '</a>';

const product = document.getElementById('product');
if (product) {
  product.innerHTML = '<p class="ProductPrice_SnowPrice__main">' + price + '</p>' + (ali ? options : '') +
    selector + '<button id="add">В корзину</button><p class="DeliveryMethodItem__datePrice">Доставка бесплатно</p>';
  for (const option of product.querySelectorAll('.Sku button')) {
    option.addEventListener('click', () => {
      for (const button of product.querySelectorAll('.Sku button'))
        button.setAttribute('aria-pressed', String(button === option));
    });
  }
  document.getElementById('minus').onclick = () => { quantity().value = Math.max(1, Number(quantity().value) - 1); };
  document.getElementById('plus').onclick = () => { quantity().value = Number(quantity().value) + 1; };
  document.getElementById('add').onclick = () => {
    const variant = product.querySelector('[aria-pressed=true]')?.textContent || '';
    const rows = basket();
    const existing = rows.find(row => row.variant === variant);
    if (existing) existing.lots += Number(quantity().value);
    else rows.push({ variant, lots: Number(quantity().value) });
    localStorage.setItem('basket', JSON.stringify(rows));
    document.getElementById('add').textContent = 'В корзине';
  };
}

const cart = document.getElementById('cart');
if (cart && !ali) {
  cart.innerHTML = basket().map(row => '<table><tbody><tr><td><a href="' + productUrl + '">' + name +
    '</a></td><td>19 декабря</td><td>' + price + ' <input type="text" id="qty_12345" value="' +
    row.lots + '"></td></tr></tbody></table>').join('') || '<p>Корзина пуста</p>';
} else if (cart) {
  cart.innerHTML = basket().map(row => '<article><a href="' + productUrl + '">' + name +
    '</a><div class="ProductDescription__subtitle">' + row.variant + '</div><p>' + price +
    '</p><div class="ProductNumAction__block"><button data-testid="productDecrementButton">−</button><input type="number" value="' +
    row.lots + '"><button data-testid="productIncrementButton">+</button></div></article>').join('') || '<p>Корзина пуста</p>';
}
