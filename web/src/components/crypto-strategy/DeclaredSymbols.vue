<script setup lang="ts">
import { Badge } from '@/components/ui/badge';
defineProps<{ symbols?: string[] }>();
</script>
<template>
  <div
    v-if="symbols?.length"
    class="flex flex-wrap items-center gap-1 text-xs"
  >
    <span class="mr-1 text-muted-foreground">声明标的池 · {{ symbols.length }}</span>
    <Badge
      v-for="symbol in symbols"
      :key="symbol"
      variant="outline"
      class="font-mono text-[11px]"
    >
      {{ symbol }}
    </Badge>
  </div>
</template>
