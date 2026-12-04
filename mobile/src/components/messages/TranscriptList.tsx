/** The transcript's list, its empty state and the jump to the latest message. */
import React, { useEffect, useMemo, useState } from "react";
import {
  ActivityIndicator,
  Animated,
  Platform,
  ScrollView,
  StyleSheet,
  Text,
} from "react-native";
import { KeyboardAwareLegendList } from "@legendapp/list/keyboard";
import Reanimated, { useAnimatedStyle } from "react-native-reanimated";
import type {
  LegendListRef,
  OnViewableItemsChangedInfo,
} from "@legendapp/list/react-native";
import { ArrowDown } from "lucide-react-native";
import type { HarnessMessage } from "@opencuria/chat-core/harness";
import { messageRenderKey } from "@opencuria/chat-core/optimisticPrompts";
import { useHiddenBottom } from "../../ui/chromeInset";
import { IconButton } from "../../ui/controls";
import { useTheme } from "../../ui/theme";
import { useChatLayout } from "../ChatLayout";
import type { EndPullScrollHandlers } from "../EndPull";
import { styles } from "./transcriptShared";

const VIEWABILITY = { itemVisiblePercentThreshold: 1 };

/** Stay pinned to the newest output while it streams in and grows. */
const FOLLOW_END = {
  animated: false,
  on: { dataChange: true, itemLayout: true, layout: true },
};

/** A sent prompt keeps its row when the server's copy replaces it. */
function keyExtractor(message: HarnessMessage): string {
  return messageRenderKey(message);
}

export function TranscriptList({
  listRef,
  testID,
  data,
  renderItem,
  onViewableItemsChanged,
  onReady,
  topInset,
  scrollHandlers,
}: {
  listRef: React.RefObject<LegendListRef | null>;
  testID: string;
  data: HarnessMessage[];
  renderItem: (info: { item: HarnessMessage }) => React.JSX.Element;
  onViewableItemsChanged: (
    info: OnViewableItemsChangedInfo<HarnessMessage>,
  ) => void;
  onReady: () => void;
  topInset: number;
  scrollHandlers: EndPullScrollHandlers;
}): React.JSX.Element {
  const { theme } = useTheme();
  const layout = useChatLayout();
  return (
    <KeyboardAwareLegendList
      ref={listRef}
      testID={testID}
      data={data}
      renderItem={renderItem}
      // Rendered rows update only for new item data or extraData, not for
      // a new renderItem. Row state such as media visibility lives in its
      // closure, so the callback itself is the extra data.
      extraData={renderItem}
      keyExtractor={keyExtractor}
      estimatedItemSize={220}
      drawDistance={600}
      onViewableItemsChanged={onViewableItemsChanged}
      viewabilityConfig={VIEWABILITY}
      initialScrollAtEnd
      onReady={onReady}
      maintainScrollAtEnd={FOLLOW_END}
      maintainVisibleContentPosition
      recycleItems={false}
      contentInsetEndAdjustment={layout.dockHeight}
      keyboardOffset={layout.keyboardOffset}
      keyboardLiftBehavior="whenAtEnd"
      // Short transcripts must stay draggable in the inset area, so the
      // keyboard can be pulled down from anywhere (facebook/react-native#54123).
      applyWorkaroundForContentInsetHitTestBug={Platform.OS === "ios"}
      keyboardDismissMode={layout.keyboardDismissMode}
      keyboardShouldPersistTaps="handled"
      // Insets are owned by the keyboard-aware list, never by UIKit.
      automaticallyAdjustContentInsets={false}
      contentInsetAdjustmentBehavior="never"
      showsVerticalScrollIndicator={false}
      contentContainerStyle={[
        styles.listContent,
        { paddingTop: styles.listContent.paddingTop + topInset },
      ]}
      style={{ backgroundColor: theme.background }}
      {...scrollHandlers}
      scrollEventThrottle={16}
    />
  );
}

/** Floats just above the composer and rides along with the keyboard. */
export function JumpToLatest({
  visible,
  onPress,
}: {
  visible: boolean;
  onPress: () => void;
}): React.JSX.Element {
  const { theme } = useTheme();
  const { dockOffset, dockShift } = useChatLayout();
  const lift = useHiddenBottomLift(1);
  const [appearance] = useState(() => new Animated.Value(visible ? 1 : 0));
  useEffect(() => {
    Animated.spring(appearance, {
      toValue: visible ? 1 : 0,
      speed: 28,
      bounciness: 0,
      useNativeDriver: true,
    }).start();
  }, [appearance, visible]);
  const style = useMemo(
    () => [
      styles.jumpButton,
      {
        opacity: appearance,
        transform: [
          ...dockShift(1),
          { translateY: -(dockOffset + 10) },
          {
            scale: appearance.interpolate({
              inputRange: [0, 1],
              outputRange: [0.8, 1],
            }),
          },
        ],
      },
    ],
    [appearance, dockOffset, dockShift],
  );
  return (
    <Reanimated.View
      pointerEvents="box-none"
      style={[StyleSheet.absoluteFill, lift]}
    >
      <Animated.View
        pointerEvents={visible ? "box-none" : "none"}
        accessibilityElementsHidden={!visible}
        importantForAccessibility={visible ? "auto" : "no-hide-descendants"}
        style={style}
      >
        <IconButton
          icon={<ArrowDown size={20} color={theme.text} />}
          symbol="arrow.down"
          tone="floating"
          label="Scroll to latest message"
          onPress={onPress}
          testID="chat-scroll-to-latest"
        />
      </Animated.View>
    </Reanimated.View>
  );
}

/**
 * Raises content by a share of the layout's part below the visible area
 * (`HiddenBottomContext`), on the UI thread: 1 keeps it above the docked
 * composer, ½ centers it in what remains visible.
 */
function useHiddenBottomLift(share: number) {
  const hiddenBottom = useHiddenBottom();
  return useAnimatedStyle(() => ({
    transform: [{ translateY: -hiddenBottom.value * share }],
  }));
}

/**
 * New chats greet in the middle of the space left between header, composer
 * and keyboard. It still scrolls, so the keyboard can be dragged away here too.
 */
export function EmptyTranscript({
  loading,
  text,
  content,
  topInset,
  testID,
  scrollHandlers,
}: {
  loading: boolean;
  text: string;
  content?: React.ReactNode;
  topInset: number;
  testID: string;
  scrollHandlers: EndPullScrollHandlers;
}): React.JSX.Element {
  const { theme } = useTheme();
  const { dockOffset, dockShift, keyboardDismissMode } = useChatLayout();
  const lift = useHiddenBottomLift(0.5);
  const centered = useMemo(
    () => ({
      transform: [
        ...dockShift(0.5),
        { translateY: (topInset - dockOffset) / 2 },
      ],
    }),
    [dockOffset, dockShift, topInset],
  );
  return (
    <ScrollView
      testID={testID}
      style={{ backgroundColor: theme.background }}
      contentContainerStyle={[
        styles.empty,
        content ? styles.emptyContent : null,
      ]}
      keyboardDismissMode={keyboardDismissMode}
      keyboardShouldPersistTaps="handled"
      showsVerticalScrollIndicator={false}
      alwaysBounceVertical
      scrollEventThrottle={16}
      {...scrollHandlers}
    >
      <Reanimated.View style={[lift, content ? styles.emptyFill : null]}>
        <Animated.View style={[centered, content ? styles.emptyFill : null]}>
          {loading ? (
            <ActivityIndicator
              testID="chat-loading"
              accessibilityLabel="Loading chat"
              color={theme.mutedText}
            />
          ) : (
            (content ?? (
              <Text style={[styles.emptyTitle, { color: theme.text }]}>
                {text}
              </Text>
            ))
          )}
        </Animated.View>
      </Reanimated.View>
    </ScrollView>
  );
}
