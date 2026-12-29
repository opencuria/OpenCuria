<!--
  AuthCard — the centered card of the pages people reach signed out or from a
  link they were sent: password reset and invitations.
-->
<script setup lang="ts">
import OpenCuriaLogo from '@/components/branding/OpenCuriaLogo.vue'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card'

defineProps<{ title: string; description?: string | undefined }>()
</script>

<template>
  <div class="min-h-screen flex items-center justify-center bg-background px-4">
    <Card class="w-full max-w-sm">
      <CardContent class="pt-6">
        <div class="mb-6 flex items-center justify-center gap-3">
          <OpenCuriaLogo motion="enter" class="h-14 w-auto" alt="OpenCuria" />
        </div>
        <CardHeader class="px-0 pb-4 text-center">
          <CardTitle class="text-xl">{{ title }}</CardTitle>
          <CardDescription v-if="description" data-testid="auth-card-description">
            {{ description }}
          </CardDescription>
        </CardHeader>
        <slot />
      </CardContent>
    </Card>
  </div>
</template>
