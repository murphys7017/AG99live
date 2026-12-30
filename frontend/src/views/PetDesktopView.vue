<script setup lang="ts">
import DesktopPetCanvas from "../components/DesktopPetCanvas.vue";
import PmxPetCanvas from "../components/PmxPetCanvas.vue";
import { providePetDesktopRuntime } from "../app/usePetDesktopRuntime";
import { useAvatarSelection } from "../avatar3d/selection";
import { useDesktopBridge } from "../desktop-bridge/useDesktopBridge";

const {
  selectedModel,
  live2dPresentationSettings,
  pmxIdleEnabled,
  stageMessage,
  showContextMenu,
  reportRendererStatus,
} = providePetDesktopRuntime();
const bridge = useDesktopBridge();
const { kind: avatarKind, pmxModelPath } = useAvatarSelection();
</script>

<template>
  <main
    class="desktop-shell desktop-shell--pet"
    @contextmenu.prevent="showContextMenu"
  >
    <DesktopPetCanvas
      v-if="avatarKind === 'live2d'"
      :selected-model="selectedModel"
      :live2d-presentation-settings="live2dPresentationSettings"
      :stage-message="stageMessage"
      @renderer-status-change="reportRendererStatus"
    />
    <PmxPetCanvas
      v-else
      :model-path="pmxModelPath"
      :http-base-url="bridge.state.snapshot.httpBaseUrl"
      :idle-enabled="pmxIdleEnabled"
      @renderer-status-change="reportRendererStatus"
    />
  </main>
</template>
