import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';
import { runInNewContext } from 'node:vm';

const script = readFileSync(new URL('../Desktop/page-tools.js', import.meta.url), 'utf8');

function frame(src, { badge = false, rendered = true } = {}) {
  return {
    src,
    title: 'reCAPTCHA',
    closest: selector => selector === '.grecaptcha-badge' && badge,
    getBoundingClientRect: () => ({ width: 256, height: 80 }),
    getClientRects: () => [{}],
    checkVisibility: () => rendered,
  };
}

function reason(frames, controls = [], forms = {}) {
  return runInNewContext(script + '\nprotectedPage();', {
    URL,
    location: new URL('https://www.promelec.ru/basket/'),
    document: {
      title: 'Корзина',
      querySelectorAll: selector => {
        if (selector === 'iframe') return frames;
        if (selector.includes('[data-sitekey]')) return controls;
        if (selector.includes('[type=password]')) return forms.account ?? [];
        if (selector.includes('[autocomplete^=cc-]')) return forms.checkout ?? [];
        return [];
      },
    },
    getComputedStyle: () => ({ visibility: 'visible', opacity: '1' }),
  });
}

test('ordinary catalogue and basket pages can display an invisible reCAPTCHA badge', () => {
  for (const host of ['www.google.com', 'www.recaptcha.net']) {
    assert.equal(reason([frame(`https://${host}/recaptcha/api2/anchor?size=invisible`, { badge: true })]), null);
  }
});

test('a button carrying a reCAPTCHA site key does not open manual mode', () => {
  const action = { ...frame(''), matches: selector => selector.split(',').includes('button') };
  assert.equal(reason([], [action]), null);
});

test('a rendered CAPTCHA input still requests manual control', () => {
  const input = { ...frame(''), matches: () => false };
  assert.equal(reason([], [input]), 'captcha');
});

test('an active challenge still requests manual control', () => {
  const badge = frame('https://www.google.com/recaptcha/api2/anchor?size=invisible', { badge: true });
  const hidden = frame('https://www.google.com/recaptcha/api2/bframe', { rendered: false });
  assert.equal(reason([badge, hidden]), null);
  assert.equal(reason([badge, frame('https://www.google.com/recaptcha/api2/bframe')]), 'captcha');
  assert.equal(reason([frame('https://www.google.com/recaptcha/api2/anchor?size=normal', { badge: true })]), 'captcha');
  assert.equal(reason([frame('https://challenges.cloudflare.com/cdn-cgi/challenge-platform/widget')]), 'captcha');
});

test('only rendered sign-in and payment fields request manual control', () => {
  const hidden = frame('', { rendered: false });
  const shown = frame('');
  assert.equal(reason([], [], { account: [hidden], checkout: [hidden] }), null);
  assert.equal(reason([], [], { account: [shown] }), 'account');
  assert.equal(reason([], [], { checkout: [shown] }), 'checkout');
});
