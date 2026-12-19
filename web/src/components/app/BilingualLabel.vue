<script setup lang="ts">
import { computed } from 'vue';
import MetricHint from '@/components/app/MetricHint.vue';
import { enumLabel, metricLabel, type Bilingual } from '@/i18n/labels';

const props = withDefaults(defineProps<{
  /** Glossary key from metricLabels, or raw Chinese. */
  label?: string;
  zh?: string;
  en?: string;
  /** Look up enumLabels for business enums (API value unchanged). */
  enumValue?: string | null;
  /** Table-header compact: Chinese only; English stays in aria-label. */
  compact?: boolean;
  /** Stack English under Chinese (default) or inline. */
  inline?: boolean;
  description?: string;
  wrap?: boolean;
}>(), {
  label: undefined,
  zh: undefined,
  en: undefined,
  enumValue: undefined,
  description: undefined,
  compact: false,
  inline: false,
  wrap: false,
});

const pair = computed<Bilingual>(() => {
  if (props.enumValue != null && props.enumValue !== '') return enumLabel(props.enumValue);
  if (props.zh != null || props.en != null) return { zh: props.zh || '', en: props.en || '' };
  if (props.label) return metricLabel(props.label);
  return { zh: '', en: '' };
});

const aria = computed(() => {
  const { zh, en } = pair.value;
  return en && en !== zh ? `${zh}（${en}）` : zh;
});
</script>

<template>
  <span
    class="inline-flex min-w-0 items-start gap-1"
    :class="compact ? 'max-w-full' : ''"
    :aria-label="aria"
    data-slot="bilingual-label"
  >
    <span
      class="min-w-0"
      :class="inline ? 'inline-flex flex-wrap items-baseline gap-x-1.5' : 'flex flex-col gap-0.5'"
    >
      <span :class="wrap ? 'whitespace-normal break-words' : 'truncate'">{{ pair.zh }}</span>
      <span
        v-if="pair.en && !compact && pair.en !== pair.zh"
        class="text-[max(0.6875rem,0.72em)] font-normal tracking-wide text-muted-foreground"
        :class="wrap ? 'whitespace-normal break-words' : 'truncate'"
      >{{ pair.en }}</span>
    </span>
    <MetricHint
      v-if="description"
      :label="pair.zh"
      :description="description"
    />
  </span>
</template>
