import React from 'react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import App from './App';

/**
 * Blad pobrania danych nie moze wygladac jak "brak danych": dashboard z zerami
 * jest mylacy. Baner z ponowieniem ma sie pokazac po bledzie i zniknac po udanym
 * pobraniu.
 */

const odpowiedz = (dane) => ({ ok: true, status: 200, json: () => Promise.resolve(dane) });

const zDanymi = (url) => {
  if (url.endsWith('/status')) return odpowiedz({ bankroll: 100, stats: {} });
  if (url.endsWith('/auth/me')) return odpowiedz({ birth_ym: '1990-01' });
  if (url.endsWith('/coupons/active') || url.endsWith('/bankroll/history')) return odpowiedz([]);
  return odpowiedz({});
};

beforeEach(() => {
  window.history.replaceState({}, '', '/');
  localStorage.setItem('fs_token', 'a.e30.c');
});

describe('baner bledu pobierania danych', () => {
  it('pokazuje baner z ponowieniem, gdy fetch pada, i chowa go po udanym ponowieniu', async () => {
    let dziala = false;
    global.fetch = vi.fn((url) => (
      dziala ? Promise.resolve(zDanymi(url)) : Promise.reject(new TypeError('Failed to fetch'))
    ));
    vi.spyOn(console, 'error').mockImplementation(() => {});

    render(<App />);

    expect(await screen.findByText(/Nie udało się pobrać danych/)).toBeInTheDocument();

    dziala = true;
    fireEvent.click(screen.getByText('Spróbuj ponownie'));

    await waitFor(() => {
      expect(screen.queryByText(/Nie udało się pobrać danych/)).not.toBeInTheDocument();
    });
  });

  it('bez bledu banera nie ma', async () => {
    global.fetch = vi.fn((url) => Promise.resolve(zDanymi(url)));
    render(<App />);
    await screen.findByText(/Witaj,/);
    expect(screen.queryByText(/Nie udało się pobrać danych/)).not.toBeInTheDocument();
  });
});

describe('sesja', () => {
  const token = (nr) => `a.e30.${nr}`;

  it('po resecie hasla i zalogowaniu wpuszcza do aplikacji', async () => {
    localStorage.clear();
    window.history.replaceState({}, '', '/reset-password?token=abc');
    global.fetch = vi.fn((url) => Promise.resolve(
      url.endsWith('/auth/login') ? odpowiedz({ access_token: token(1) }) : zDanymi(url)
    ));
    const { container } = render(<App />);

    fireEvent.change(container.querySelector('input[type="password"]'), { target: { value: 'nowe-haslo-1' } });
    fireEvent.submit(container.querySelector('form'));
    await screen.findByText(/Hasło zmienione/);
    expect(window.location.pathname + window.location.search).toBe('/');

    fireEvent.change(container.querySelector('#pole-login'), { target: { value: 'jan' } });
    fireEvent.change(container.querySelector('input[type="password"]'), { target: { value: 'nowe-haslo-1' } });
    fireEvent.submit(container.querySelector('form'));
    expect(await screen.findByText(/Witaj,/)).toBeInTheDocument();
  });

  it('po wylogowaniu nastepna osoba nie widzi danych poprzedniej', async () => {
    let zawieszone = false;
    global.fetch = vi.fn((url) => {
      if (url.endsWith('/auth/login')) return Promise.resolve(odpowiedz({ access_token: token(2) }));
      if (zawieszone) return new Promise(() => {});
      return Promise.resolve(url.endsWith('/status') ? odpowiedz({ bankroll: 98765, stats: {} }) : zDanymi(url));
    });
    const { container } = render(<App />);
    await screen.findByText(/Witaj,/);
    expect(container.textContent).toMatch(/98\D?765/);

    zawieszone = true;
    fireEvent.click(screen.getAllByText(/Wyloguj się/)[0]);
    fireEvent.change(container.querySelector('#pole-login'), { target: { value: 'ola' } });
    fireEvent.change(container.querySelector('input[type="password"]'), { target: { value: 'haslo-oli-1' } });
    fireEvent.submit(container.querySelector('form'));

    expect(await screen.findByText(/Ładowanie Twojego/)).toBeInTheDocument();
    expect(container.textContent).not.toMatch(/98\D?765/);
  });

  it('401 na zapytanie ze starym tokenem nie wylogowuje nowej sesji', async () => {
    let odpowiedzNaStary;
    let staryWyslany = false;
    global.fetch = vi.fn((url, opcje) => {
      if (url.endsWith('/auth/login')) return Promise.resolve(odpowiedz({ access_token: token(2) }));
      const stary = opcje?.headers?.Authorization === 'Bearer a.e30.c';
      if (stary && url.endsWith('/auth/me') && !staryWyslany) {
        staryWyslany = true;
        return new Promise((ok) => { odpowiedzNaStary = ok; });
      }
      return Promise.resolve(zDanymi(url));
    });
    const { container } = render(<App />);
    await screen.findByText(/Witaj,/);
    fireEvent.click(screen.getAllByText(/Wyloguj się/)[0]);
    fireEvent.change(container.querySelector('#pole-login'), { target: { value: 'ola' } });
    fireEvent.change(container.querySelector('input[type="password"]'), { target: { value: 'haslo-oli-1' } });
    fireEvent.submit(container.querySelector('form'));
    await screen.findByText(/Witaj,/);

    odpowiedzNaStary({ ok: false, status: 401, json: () => Promise.resolve({}) });
    await new Promise((r) => setTimeout(r, 20));
    expect(localStorage.getItem('fs_token')).toBe(token(2));
    expect(screen.getByText(/Witaj,/)).toBeInTheDocument();
  });

  it('zmiana hasla dokonczona po wylogowaniu nie loguje z powrotem', async () => {
    let dokoncz;
    global.fetch = vi.fn((url) => (
      url.endsWith('/auth/change-password')
        ? new Promise((ok) => { dokoncz = () => ok(odpowiedz({ access_token: token(9) })); })
        : Promise.resolve(zDanymi(url))
    ));
    const { container } = render(<App />);
    await screen.findByText(/Witaj,/);
    fireEvent.click(screen.getAllByText('Ustawienia')[0]);
    await screen.findByText('Ustawienia konta');
    container.querySelectorAll('input[type="password"]').forEach((pole) => (
      fireEvent.change(pole, { target: { value: 'dlugie-haslo-1' } })
    ));
    fireEvent.click(screen.getByRole('button', { name: 'Zmień hasło' }));
    await waitFor(() => expect(dokoncz).toBeTypeOf('function'));
    fireEvent.click(screen.getAllByText(/Wyloguj się/)[0]);
    dokoncz();
    await new Promise((r) => setTimeout(r, 20));
    expect(localStorage.getItem('fs_token')).toBeNull();
    expect(container.querySelector('#pole-login')).toBeInTheDocument();
  });

  it('logowanie z linku resetu czysci dane poprzedniej osoby', async () => {
    window.history.replaceState({}, '', '/reset-password?token=abc');
    global.fetch = vi.fn((url, opcje) => {
      if (url.endsWith('/auth/login')) return Promise.resolve(odpowiedz({ access_token: token(2) }));
      if (url.endsWith('/auth/reset-password')) return Promise.resolve(odpowiedz({}));
      if (opcje?.headers?.Authorization === `Bearer ${token(2)}`) return Promise.reject(new TypeError('siec'));
      return Promise.resolve(url.endsWith('/status') ? odpowiedz({ bankroll: 98765, stats: {} }) : zDanymi(url));
    });
    vi.spyOn(console, 'error').mockImplementation(() => {});
    const { container } = render(<App />);
    await new Promise((r) => setTimeout(r, 20));
    const wpisz = (sel, value) => fireEvent.change(container.querySelector(sel), { target: { value } });
    wpisz('input[type="password"]', 'nowe-haslo-1');
    fireEvent.submit(container.querySelector('form'));
    await screen.findByText(/Hasło zmienione/);
    wpisz('#pole-login', 'ola');
    wpisz('input[type="password"]', 'nowe-haslo-1');
    fireEvent.submit(container.querySelector('form'));
    expect(await screen.findByText(/Nie udało się pobrać danych/)).toBeInTheDocument();
    expect(container.textContent).not.toMatch(/98\D?765/);
  });

  it('204 bez tresci (dezaktywacja konta) nie jest bledem', async () => {
    localStorage.setItem('fs_token', `a.${btoa(JSON.stringify({ adm: true }))}.c`);
    const jan = { id: 7, username: 'jan-testowy', is_active: true, is_admin: false };
    global.fetch = vi.fn((url, opcje) => {
      if (opcje?.method === 'DELETE') {
        return Promise.resolve({ ok: true, status: 204, json: () => Promise.reject(new SyntaxError('Unexpected end')) });
      }
      if (url.endsWith('/admin/model-vs-live')) return Promise.reject(new TypeError('poza testem'));
      return Promise.resolve(url.endsWith('/admin/users') ? odpowiedz([jan]) : zDanymi(url));
    });
    render(<App />);
    await screen.findByText(/Witaj,/);
    fireEvent.click(screen.getAllByText('Panel')[0]);
    await screen.findByText('jan-testowy');
    fireEvent.click(screen.getByRole('button', { name: /ezaktywuj/ }));
    await waitFor(() => expect(
      global.fetch.mock.calls.filter(([u]) => u.endsWith('/admin/users'))
    ).toHaveLength(2));
    expect(screen.queryByText(/Unexpected end/)).not.toBeInTheDocument();
    expect(screen.getByText('jan-testowy')).toBeInTheDocument();
  });
});
