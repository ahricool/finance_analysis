import { expect, it } from 'vitest';
import { simulationMetrics } from '../cryptoSimulation';
import type { SimulationAccount } from '@/api/cryptoStrategy';

const account: SimulationAccount = { strategy: 'test', name: 'test', symbol: 'Top-3', status: 'RUNNING', started: 0,
  evaluated: 365 * 86_400_000 / 2, equity: 1100, realized: 40, unrealized: 60, price: null, quote_time: null, trades: [] };

it('annualizes actual account equity including floating P&L over elapsed fractional days', () => {
  const result = simulationMetrics(account, 1000);
  expect(result.days).toBe(182.5);
  expect(result.pnl).toBe(100);
  expect(result.change).toBeCloseTo(0.1);
  expect(result.annual).toBeCloseTo(0.21);
  expect(simulationMetrics({ ...account, equity: 0 }, 1000).annual).toBe(-1);
  expect(simulationMetrics({ ...account, equity: 900 }, 1000).annual).toBeCloseTo(-0.19);
});

it('keeps unavailable data distinct from zero and suppresses undefined annualized results', () => {
  expect(simulationMetrics()).toEqual({ days: null, pnl: null, change: null, annual: null });
  expect(simulationMetrics({ ...account, equity: null }, 1000).pnl).toBeNull();
  expect(simulationMetrics({ ...account, evaluated: 0 }, 1000).annual).toBeNull();
  expect(simulationMetrics({ ...account, evaluated: -1 }, 1000).days).toBeNull();
  expect(simulationMetrics({ ...account, evaluated: 1 }, 1000).annual).toBeNull();
});
