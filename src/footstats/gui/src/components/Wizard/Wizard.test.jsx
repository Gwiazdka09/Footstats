import React from 'react';
import { describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import CouponWizard from './CouponWizard';
import BetBuilderPanel from './BetBuilderPanel';

describe('CouponWizard', () => {
  it('blad pobrania meczow widac w kroku 1 i mozna ponowic', async () => {
    const mecz = { id: 1, gosp: 'Legia', gosc: 'Lech', liga: 'Ekstraklasa', data_full: '2026-12-24T20:00:00Z' };
    const apiFetch = vi.fn().mockRejectedValueOnce(new Error('Serwer nie odpowiada')).mockResolvedValue([mecz]);
    render(<CouponWizard apiFetch={apiFetch} onComplete={vi.fn()} onCancel={vi.fn()} />);
    expect(await screen.findByText(/Serwer nie odpowiada/)).toBeInTheDocument();
    fireEvent.click(screen.getByText('Spróbuj ponownie'));
    expect(await screen.findByText('Legia vs Lech')).toBeInTheDocument();
    expect(screen.getByText('24.12, 21:00')).toBeInTheDocument();
    expect(screen.queryByText(/Serwer nie odpowiada/)).not.toBeInTheDocument();
  });
});

describe('BetBuilderPanel', () => {
  const stan = (wybrane, szansa) => ({
    combo_szansa: szansa,
    rynki: ['1', 'Over 1.5'].map(r => ({ rynek: r, szansa: 50, allowed: true, wybrany: wybrane.includes(r) })),
  });

  it('nie dodaje combo z kursem poprzedniego zestawu', async () => {
    let oddaj;
    const apiFetch = vi.fn((_, { body }) => {
      const { selected } = JSON.parse(body);
      if (selected.length < 2) return Promise.resolve(stan(selected, 50));
      return new Promise((ok) => { oddaj = () => ok(stan(selected, 40)); });
    });
    const onAddCombo = vi.fn();
    render(<BetBuilderPanel apiFetch={apiFetch} match={{ id: 1 }} onAddCombo={onAddCombo} />);
    fireEvent.click(await screen.findByRole('button', { name: /^1/ }));
    await waitFor(() => expect(screen.getByText('50%', { selector: '.font-bold' })).toBeInTheDocument());
    fireEvent.click(screen.getByRole('button', { name: /^Over/ }));
    const dodaj = await screen.findByRole('button', { name: /Dodaj combo/ });
    expect(dodaj).toBeDisabled();
    oddaj();
    await waitFor(() => expect(dodaj).toBeEnabled());
    fireEvent.click(dodaj);
    expect(onAddCombo).toHaveBeenCalledWith({ id: 1 }, ['1', 'Over 1.5'], 40, 2.5);
  });
});
