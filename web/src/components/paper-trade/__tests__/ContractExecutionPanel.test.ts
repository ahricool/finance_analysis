import { flushPromises, mount } from '@vue/test-utils';
import { expect, it, vi } from 'vitest';
import { changeLeverageMode, loadExecution, type ExecutionView } from '@/api/cryptoStrategy';
import ContractExecutionPanel from '../ContractExecutionPanel.vue';
import AppConfirmDialog from '@/components/app/AppConfirmDialog.vue';
import PaperTable from '../PaperTable.vue';
import { Switch } from '@/components/ui/switch';

vi.mock('@/api/cryptoStrategy', async original => ({
  ...await original<typeof import('@/api/cryptoStrategy')>(), loadExecution: vi.fn(), changeLeverageMode: vi.fn(),
}));

it.each(['paper', 'live'] as const)('confirms mode changes and displays both leverages in %s', async environment => {
  const view: ExecutionView = {
    leverage_mode: 'fixed', strategy_symbols: ['QQQUSDT'], declared_symbols: ['QQQUSDT'],
    leverages: { QQQUSDT: 2 }, fresh: true, leverage_batch: null, commands: [],
    target: { strategy: 'tradfi_trend_recovery_4h_1x', revision: 1, gross_cap: 3,
      targets: { QQQUSDT: { weight: '.10', leverage: 12 } } },
  };
  const next: ExecutionView = { ...view, leverage_mode: 'flexible' };
  vi.mocked(loadExecution).mockResolvedValueOnce(view).mockResolvedValue(next);
  vi.mocked(changeLeverageMode).mockResolvedValue(next);
  const panel = mount(ContractExecutionPanel, {
    props: { environment }, global: { stubs: { AppConfirmDialog: true, ContractLink: true } },
  });
  try {
    await flushPromises();
    expect(panel.get('h2').text()).toBe('合约杠杆');
    expect(panel.get('input[type="range"]').attributes('max')).toBe('10');
    panel.getComponent(Switch).vm.$emit('update:modelValue', true);
    await flushPromises();
    const dialog = panel.findAllComponents(AppConfirmDialog).find(d => d.props('open'))!;
    expect(dialog.props('description')).toContain('1–20×');
    expect(changeLeverageMode).not.toHaveBeenCalled();
    dialog.vm.$emit('confirm');
    await flushPromises();
    expect(changeLeverageMode).toHaveBeenCalledWith(environment, 'flexible');
    expect(panel.find('input[type="range"]').exists()).toBe(false);
    expect(panel.text()).toContain('保证金不足时先减仓，全平优先');
    const cells = panel.getComponent(PaperTable).findAll('tbody td').map(cell => cell.text());
    expect(cells.slice(-4)).toEqual(['10.00', '12×', '2×', '120.00']);
  } finally {
    panel.unmount();
    vi.clearAllMocks();
  }
});
