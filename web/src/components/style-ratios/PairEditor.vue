<script setup lang="ts">
import { computed, ref } from 'vue';
import StockAutocomplete from '@/components/StockAutocomplete/StockAutocomplete.vue';
import { Input } from '@/components/ui/input';
import { Button } from '@/components/ui/button';
import FieldSelect from '@/components/forms/FieldSelect.vue';
import { identity, options, type Card, type Edit, type Market } from '@/types/styleRatios';
const props = defineProps<{ card?: Card; market: Market; busy: boolean }>();
const emit = defineEmits<{ save: [edit: Edit, key?: string]; cancel: [] }>();
const cfg = props.card?.config;
const name = ref(cfg?.name || ''),
  rule = ref(cfg?.rule || 'trend'),
  confirm = ref(cfg?.confirm || 5);
const legs = ref(
  [0, 1].map((i) => {
    const l = props.card?.legs[i];
    return { label: l ? identity(l) : '', code: l?.code || '' };
  }),
);
const lower = ref(String(cfg?.lower ?? '')),
  upper = ref(String(cfg?.upper ?? '')),
  stop = ref(String(cfg?.stop ?? '')),
  warning = ref('');
const staged = computed(() => legs.value[0].code === '159915.SZ' && legs.value[1].code === '515080.SH');
function reset() {
  lower.value = upper.value = stop.value = '';
  if (['fixed', 'staged'].includes(rule.value)) rule.value = 'trend';
  warning.value = '方向或标的已改变，固定阈值已清除。';
}
function select(i: number, code: string, label?: string, kind?: string) {
  if (kind !== 'etf') {
    warning.value = '请从搜索结果选择 ETF';
    return;
  }
  legs.value[i] = { code, label: code + ' - ' + (label || '名称暂缺') };
}
function save() {
  emit(
    'save',
    {
      market: props.market,
      name: name.value,
      a: legs.value[0].code,
      b: legs.value[1].code,
      rule: rule.value,
      confirm: Number(confirm.value),
      lower: lower.value ? Number(lower.value) : null,
      upper: upper.value ? Number(upper.value) : null,
      stop: staged.value && stop.value ? Number(stop.value) : null,
    },
    props.card?.private ? props.card.key : undefined,
  );
}
</script>
<template>
  <form
    class="space-y-4 rounded-xl border bg-card p-4 text-sm"
    @submit.prevent="save"
  >
    <h2 class="font-semibold">
      {{ card?.private ? '编辑个人组合' : card ? '复制为个人组合' : '新建 ETF 组合' }}
    </h2>
    <div class="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
      <label>名称<Input
        v-model="name"
        required
        maxlength="64"
      /></label>
      <label
        v-for="(leg, i) in legs"
        :key="i"
      >{{ i ? 'B · 分母' : 'A · 分子'
      }}<StockAutocomplete
        :model-value="leg.label"
        :market="market"
        placeholder="搜索已维护的 ETF"
        @update:model-value="
          (v) => {
            leg.label = v;
            leg.code = '';
            reset();
          }
        "
        @submit="(c, n, _, __, kind) => select(i, c, n, kind)"
      /></label>
      <FieldSelect
        v-model="rule"
        label="默认规则"
        :options="options(['reverse', 'momentum', 'trend', 'fixed', ...(staged ? ['staged'] : [])])"
      />
      <label>连续确认天数<Input
        v-model="confirm"
        type="number"
        min="1"
        max="60"
        required
      /></label>
      <label>下限<Input
        v-model="lower"
        type="number"
        step="any"
        :required="rule === 'fixed' || rule === 'staged'"
      /></label>
      <label v-if="staged">停投线<Input
        v-model="stop"
        type="number"
        step="any"
        :required="rule === 'staged'"
      /></label>
      <label>上限<Input
        v-model="upper"
        type="number"
        step="any"
        :required="!!lower"
      /></label>
    </div>
    <p class="text-muted-foreground">
      以共同首日为 1，阈值使用归一化单位。修改组合后需重新订阅。{{ warning }}
    </p>
    <div class="flex flex-wrap gap-2">
      <Button
        type="button"
        variant="outline"
        @click="
          legs.reverse();
          reset();
        "
      >
        交换 A / B
      </Button>
      <Button
        type="submit"
        :disabled="busy || legs.some((l) => !l.code)"
      >
        保存
      </Button>
      <Button
        type="button"
        variant="ghost"
        @click="emit('cancel')"
      >
        取消
      </Button>
    </div>
  </form>
</template>
