<script setup lang="ts">
import { computed } from 'vue';
import { ExternalLink } from 'lucide-vue-next';
import DeclaredSymbols from '@/components/crypto-strategy/DeclaredSymbols.vue';
import { Badge } from '@/components/ui/badge';

export interface StrategyMetadataLike {
  strategy_key?: string;
  strategyKey?: string;
  name?: string;
  research_id?: string;
  researchId?: string;
  research_round?: string;
  researchRound?: string;
  research_url?: string | null;
  researchUrl?: string | null;
  category?: string;
  direction?: string;
  cadence?: string;
  universe?: string;
  declared_symbols?: string[];
  exposure?: string;
  summary?: string;
}

const props = defineProps<{
  strategyKey: string;
  metadata?: StrategyMetadataLike | null;
  fallbackDescription?: string | null;
  version?: string | null;
}>();

const keyText = computed(() => props.metadata?.strategy_key ?? props.metadata?.strategyKey ?? props.strategyKey);
const researchId = computed(() => props.metadata?.research_id ?? props.metadata?.researchId ?? '');
const researchRound = computed(() => props.metadata?.research_round ?? props.metadata?.researchRound ?? '');
const researchUrl = computed(() => {
  const raw = (props.metadata?.research_url ?? props.metadata?.researchUrl ?? '').trim();
  return /^https?:\/\//i.test(raw) ? raw : '';
});
const summaryText = computed(() => props.metadata?.summary ?? props.fallbackDescription ?? '');
</script>

<template>
  <div
    class="mt-2 min-w-0 space-y-1.5 text-left"
    data-testid="strategy-detail-metadata"
  >
    <div class="flex min-w-0 flex-wrap items-center gap-1.5 text-xs">
      <Badge
        variant="outline"
        class="h-auto max-w-full whitespace-normal break-all font-mono text-[11px]"
      >
        {{ keyText }}
      </Badge>
      <Badge
        v-if="metadata?.category"
        variant="secondary"
      >
        {{ metadata.category }}
      </Badge>
      <Badge
        v-if="metadata?.direction"
        variant="outline"
      >
        {{ metadata.direction }}
      </Badge>
      <Badge
        v-if="version"
        variant="outline"
      >
        v{{ version }}
      </Badge>
      <span
        v-if="researchId"
        class="min-w-0 break-all text-muted-foreground"
      >
        研究原型：<span class="font-mono text-foreground">{{ researchId }}</span>
      </span>
    </div>
    <DeclaredSymbols :symbols="metadata?.declared_symbols" />
    <p
      v-if="summaryText"
      class="line-clamp-2 text-xs leading-relaxed text-muted-foreground sm:line-clamp-none"
    >
      {{ summaryText }}
    </p>
    <div
      v-if="metadata"
      class="hidden flex-wrap items-center gap-x-4 gap-y-1 text-xs text-muted-foreground sm:flex"
    >
      <span v-if="metadata.cadence">
        节奏：<span class="text-foreground">{{ metadata.cadence }}</span>
      </span>
      <span v-if="metadata.universe">
        标的池：<span class="text-foreground">{{ metadata.universe }}</span>
      </span>
      <span v-if="metadata.exposure">
        敞口：<span class="text-foreground">{{ metadata.exposure }}</span>
      </span>
      <span v-if="researchRound">
        调研：<a
          v-if="researchUrl"
          :href="researchUrl"
          target="_blank"
          rel="noopener noreferrer"
          class="inline-flex items-center gap-0.5 text-foreground underline underline-offset-2 hover:text-primary"
        >
          {{ researchRound }}<ExternalLink
            class="size-3"
            aria-hidden="true"
          />
        </a>
        <span
          v-else
          class="text-foreground"
        >{{ researchRound }}</span>
      </span>
    </div>
  </div>
</template>
