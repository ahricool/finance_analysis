import { describe, expect, it } from 'vitest';
import type { Detail, Leg, Signal } from '@/types/styleRatios';
import { ratioLabels } from '../styleRatioLabels';
import { ratioAnnotations } from '../styleRatioChart';

const legs = [
  { code: '588300.SH', name: '双创ETF', styleName: '双创50' },
  { code: '515080.SH', name: '红利ETF', styleName: '中证红利' },
] as Leg[];

describe('ratio legend and action descriptions', () => {
  it.each(['fixed', 'reverse', 'momentum', 'trend'])('maps both boundaries for %s', (rule) => {
    const up = rule === 'momentum' || rule === 'trend';
    const names = ratioLabels(legs, rule);
    expect(names.upperTargetsNumerator).toBe(up);
    expect(names.upper).toContain(up ? '双创50' : '中证红利');
    expect(names.lower).toContain(up ? '中证红利' : '双创50');
    expect(names.explain).not.toMatch(/转入\s*[AB]/);
    expect(names.actions.A).toBe('转入双创50');
    expect(names.actions.B).toBe('转入中证红利');
    expect(names.plans.hold_a).toBe('单持双创50');
    expect(names.weights([0, 1, 0])).toContain('中证红利 100.0%');
  });
  it('follows custom order and falls back to full security identity', () => {
    const names = ratioLabels([legs[1], { ...legs[0], styleName: '' }], 'fixed');
    expect(names.actions.A).toBe('转入中证红利');
    expect(names.actions.B).toBe('转入588300.SH - 双创ETF');
    expect(names.holding('cash')).toBe('初始现金');
    expect(ratioLabels(legs, 'staged').explain).toContain('减半');
  });
});

function detail(event: Partial<Signal> = {}) {
  return {
    legs,
    rule: 'reverse',
    points: ['01', '02', '03'].map((day, i) => ({ day, a: i + 1, b: 4, ratio: 1 + i })),
    periods: [
      { start: '01', end: '02', side: 'equal', days: 1 },
      {
        start: '02',
        end: '03',
        side: 'B',
        days: 1,
        ongoing: true,
        total: 0.1,
        opposite: 0.04,
        excess: 0.06,
        drawdown: -0.15,
      },
    ],
    events: [
      {
        day: '01',
        executed: '02',
        planned: '02',
        action: 'B',
        ratio: 1,
        status: '已模拟',
        reason: '连续 5 日高于上轨',
        outcomes: [
          { horizon: 20, excess: 0.06, status: '均亏损' },
          { horizon: 60, excess: null, status: '未到期' },
        ],
        ...event,
      },
    ],
  } as Detail;
}

describe('ratio annotations', () => {
  it('distinguishes confirmation from execution, including the shared close and terminal period', () => {
    const { markers, tooltip } = ratioAnnotations(detail(), false);
    expect(markers).toMatchObject([{ name: '转入中证红利', symbolRotate: 180, data: [['01', 1]] }]);
    expect(tooltip('01')).toContain('初始各半');
    expect(tooltip('01')).toContain('模拟成交 02 · 2.0000 / 4.0000');
    expect(tooltip('01')).toContain('20日 +6.00 均亏');
    expect(tooltip('01')).toContain('60日 未到期');
    expect(tooltip('02')).toContain('整段 · 中证红利');
    expect(tooltip('03')).toContain('超额 +6.00 pp');
    expect(ratioAnnotations(detail(), true).markers[1]).toMatchObject({ name: '模拟成交', data: [['02', 2]] });
  });
  it('shows gaps, missed executions and intermediate actions distinctly', () => {
    const missing = detail({ executed: null, status: '未执行 · 缺报价', outcomes: [] });
    missing.periods[0].gap = true;
    const { markers, tooltip } = ratioAnnotations(missing, true);
    expect(markers).toMatchObject([{ name: '未执行', symbol: 'emptyCircle', symbolRotate: 0 }]);
    expect(tooltip('01')).toContain('绩效不可用');
    expect(tooltip('01')).not.toContain('模拟成交');
    const pending = ratioAnnotations(detail({ executed: null, status: '待执行', action: 'half', outcomes: [] }), true);
    expect(pending.markers).toMatchObject([{ name: '减半双创50', symbol: 'diamond' }]);
    expect(pending.tooltip('01')).toContain('待执行 · 计划 02');
  });
});
