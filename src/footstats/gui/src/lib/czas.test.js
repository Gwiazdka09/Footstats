import { describe, expect, it } from 'vitest';
import { startMeczu } from './czas';

describe('startMeczu', () => {
  it('UTC -> czas polski, takze latem', () => {
    expect(startMeczu({ data_full: '2026-12-24T20:00:00Z' })).toBe('24.12, 21:00');
    expect(startMeczu({ data_full: '2026-07-10T19:00:00+00:00' })).toBe('10.07, 21:00');
  });

  it('pozny wieczor UTC to w Polsce nastepny dzien', () => {
    expect(startMeczu({ data: '2026-07-10', godzina: '22:30' })).toBe('11.07, 00:30');
  });

  it('stempel ze strefa jest szanowany', () => {
    expect(startMeczu({ data_full: '2026-12-24T21:00:00+01:00' })).toBe('24.12, 21:00');
  });

  it('bez godziny sama data, bez danych pusto', () => {
    expect(startMeczu({ data: '2026-12-24' })).toBe('24.12');
    expect(startMeczu({})).toBe('');
  });
});
