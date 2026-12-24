import React from 'react';
import { describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import LeaderboardView from './LeaderboardView';

describe('LeaderboardView', () => {
  it('blad pobrania oczekujacych daje komunikat, a nie ciche "brak oczekujacych"', async () => {
    const apiFetch = vi.fn((sciezka) => {
      if (sciezka.startsWith('/leaderboard/pending')) return Promise.reject(new Error('boom'));
      return Promise.resolve(sciezka === '/auth/me' ? { leaderboard_opt_in: false } : []);
    });
    render(<LeaderboardView apiFetch={apiFetch} />);
    expect(await screen.findByText(/Nie udało się pobrać listy świeżo udostępnionych/)).toBeInTheDocument();
  });

  it('ponowienie po bledzie oczekujacych usuwa baner po udanym pobraniu', async () => {
    let proby = 0;
    const apiFetch = vi.fn((sciezka) => {
      if (sciezka.startsWith('/leaderboard/pending')) {
        proby += 1;
        return proby === 1 ? Promise.reject(new Error('boom')) : Promise.resolve([]);
      }
      return Promise.resolve(sciezka === '/auth/me' ? { leaderboard_opt_in: false } : []);
    });
    render(<LeaderboardView apiFetch={apiFetch} />);
    await screen.findByText(/Nie udało się pobrać listy świeżo udostępnionych/);
    fireEvent.click(screen.getByRole('button', { name: 'Spróbuj ponownie' }));
    await waitFor(() => expect(
      screen.queryByText(/Nie udało się pobrać listy świeżo udostępnionych/)
    ).not.toBeInTheDocument());
    expect(proby).toBe(2);
  });

  it('ponowienie, ktore tez pada, zostawia baner', async () => {
    const apiFetch = vi.fn((sciezka) => {
      if (sciezka.startsWith('/leaderboard/pending')) return Promise.reject(new Error('boom'));
      return Promise.resolve(sciezka === '/auth/me' ? { leaderboard_opt_in: false } : []);
    });
    render(<LeaderboardView apiFetch={apiFetch} />);
    await screen.findByText(/Nie udało się pobrać listy świeżo udostępnionych/);
    fireEvent.click(screen.getByRole('button', { name: 'Spróbuj ponownie' }));
    await waitFor(() => expect(
      apiFetch.mock.calls.filter(([s]) => s.startsWith('/leaderboard/pending'))
    ).toHaveLength(2));
    expect(screen.getByText(/Nie udało się pobrać listy świeżo udostępnionych/)).toBeInTheDocument();
  });
});

describe('LeaderboardView: kupony i wyscigi', () => {
  const lider = (username) => ({ username, win_rate: 50, roi: 1, profit_pln: 1, wins: 1, total: 2 });
  const kupon = (id) => ({ id, status: 'ACTIVE', kupon_type: 'manual', created_at: '2026-12-20T10:00:00Z', legs: [] });

  it('blad rankingu to blad, a nie pusta lista', async () => {
    const apiFetch = vi.fn((s) => (
      s.startsWith('/leaderboard?') ? Promise.reject(new Error('boom')) : Promise.resolve(s === '/auth/me' ? {} : [])
    ));
    render(<LeaderboardView apiFetch={apiFetch} />);
    expect(await screen.findByText(/Nie udało się pobrać rankingu/)).toBeInTheDocument();
    expect(screen.queryByText(/Nikt nie jest jeszcze/)).not.toBeInTheDocument();
  });

  it('spozniona odpowiedz nie podmienia kuponow, a cudzy kupon jest tylko do odczytu', async () => {
    let oddajA;
    const apiFetch = vi.fn((s) => {
      if (s.startsWith('/leaderboard?')) return Promise.resolve([lider('ala'), lider('bob')]);
      if (s === '/leaderboard/ala/coupons') return new Promise((ok) => { oddajA = ok; });
      if (s === '/leaderboard/bob/coupons') return Promise.resolve([kupon(222)]);
      return Promise.resolve(s === '/auth/me' ? {} : []);
    });
    render(<LeaderboardView apiFetch={apiFetch} />);
    fireEvent.click(await screen.findByText('ala'));
    fireEvent.click(screen.getByText('bob'));
    await screen.findByText(/Kupon #222/);
    oddajA([kupon(111)]);
    await new Promise((r) => setTimeout(r, 20));
    expect(screen.queryByText(/Kupon #111/)).not.toBeInTheDocument();
    expect(screen.queryByText('WYGRANY')).not.toBeInTheDocument();
    expect(screen.queryByTitle(/Udostępnij/)).not.toBeInTheDocument();
  });
});
