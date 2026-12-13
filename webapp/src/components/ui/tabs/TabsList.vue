<script setup lang="ts">
import type { TabsListProps } from 'reka-ui'
import type { HTMLAttributes } from 'vue'
import type { TabsListVariants } from './variants'
import { reactiveOmit } from '@vueuse/core'
import { TabsList } from 'reka-ui'
import { cn, definedProps } from '@/lib/utils'
import { tabsListVariants } from './variants'

const props = withDefaults(
  defineProps<
    TabsListProps & {
      class?: HTMLAttributes['class']
      variant?: TabsListVariants['variant']
    }
  >(),
  {
    class: undefined,
    variant: 'default',
  },
)

const delegatedProps = reactiveOmit(props, 'class', 'variant')
</script>

<template>
  <TabsList
    data-slot="tabs-list"
    :data-variant="variant"
    v-bind="definedProps(delegatedProps)"
    :class="cn(tabsListVariants({ variant }), props.class)"
  >
    <slot />
  </TabsList>
</template>
