import React, { useState } from "react";
import { View } from "react-native";
import {
  Box,
  Button,
  CircularProgressIndicator,
  Column,
  Host,
  Icon,
  LazyColumn,
  PullToRefreshBox,
  Row,
  Shape,
  Text,
} from "@expo/ui/jetpack-compose";
import {
  Shapes,
  background,
  clip,
  defaultMinSize,
  fillMaxSize,
  fillMaxWidth,
  padding,
} from "@expo/ui/jetpack-compose/modifiers";
import { androidIcon } from "./androidIcons";
import type {
  NativeFormEmptyState,
  NativeFormProps,
  NativeFormSection,
} from "./NativeForm.types";
import { useTheme } from "./theme";
import { toneColor } from "./nativeForm/shared";

import {
  INNER_RADIUS,
  OUTER_RADIUS,
  Spinner,
  TRANSPARENT,
  controlSemantics,
} from "./nativeForm/parts.android";
import { HeaderRow } from "./nativeForm/ItemRow.android";
import { ProfileRow } from "./nativeForm/contentRows.android";
import { FormRow } from "./nativeForm/FormRow.android";

/**
 * One row of an M3 Expressive segmented list: its own rounded card with
 * larger outer corners on the first and last row of the section.
 */
function Segment({
  index,
  count,
  top,
  children,
}: React.PropsWithChildren<{
  index: number;
  count: number;
  top: number;
}>): React.JSX.Element {
  const { theme } = useTheme();
  const upper = index === 0 ? OUTER_RADIUS : INNER_RADIUS;
  const lower = index === count - 1 ? OUTER_RADIUS : INNER_RADIUS;
  return (
    <Box
      modifiers={[
        padding(16, top, 16, 0),
        fillMaxWidth(),
        clip(
          Shapes.RoundedCorner({
            topStart: upper,
            topEnd: upper,
            bottomStart: lower,
            bottomEnd: lower,
          }),
        ),
        background(theme.card),
      ]}
    >
      {children}
    </Box>
  );
}

/**
 * A section as one lazy list item: hero and profile rows on the canvas, the
 * header, one segment per row (2 dp apart) and the footer. The lazy list
 * keys items by position, so a row inserted into a section must stay inside
 * its item; otherwise every later item, e.g. a focused field, is rebuilt.
 */
function FormSection({
  section,
  first,
}: {
  section: NativeFormSection;
  first: boolean;
}): React.JSX.Element {
  const { theme } = useTheme();
  const canvas = section.rows.filter(
    (row) => row.kind === "header" || row.kind === "profile",
  );
  const rows = section.rows.filter(
    (row) => row.kind !== "header" && row.kind !== "profile",
  );
  const lead = first ? 8 : 24;
  // Space above the first header or segment after any hero rows.
  const groupTop = canvas.length ? 16 : lead;
  return (
    <Column modifiers={[fillMaxWidth()]}>
      {canvas.map((row, index) => {
        const top = index ? 8 : lead;
        return row.kind === "header" ? (
          <HeaderRow key={`${section.id}/${row.id}`} row={row} top={top} />
        ) : row.kind === "profile" ? (
          <ProfileRow key={`${section.id}/${row.id}`} row={row} top={top} />
        ) : null;
      })}
      {section.title ? (
        <Text
          key={`${section.id}/title`}
          color={theme.text}
          style={{ typography: "titleMedium", fontWeight: "600" }}
          modifiers={[padding(20, groupTop, 20, 8)]}
        >
          {section.title}
        </Text>
      ) : null}
      {rows.map((row, index) => (
        <Segment
          key={`${section.id}/${row.id}`}
          index={index}
          count={rows.length}
          top={index ? 2 : section.title ? 0 : groupTop}
        >
          <FormRow row={row} />
        </Segment>
      ))}
      {section.footer ? (
        <Text
          key={`${section.id}/footer`}
          color={toneColor(theme, section.footerTone)}
          style={{ typography: "bodySmall" }}
          modifiers={[padding(20, 8, 20, 0)]}
        >
          {section.footer}
        </Text>
      ) : null}
    </Column>
  );
}

/**
 * Empty, no-results or load-failure state: a quiet icon, a title, a
 * description and at most one ink action.
 */
function EmptyState({
  empty,
}: {
  empty: NativeFormEmptyState;
}): React.JSX.Element {
  const { theme } = useTheme();
  const { action } = empty;
  const icon = androidIcon(empty.symbol);
  const actionIcon = androidIcon(action?.symbol);
  return (
    <Column horizontalAlignment="center" verticalArrangement={{ spacedBy: 8 }}>
      {icon ? <Icon source={icon} tint={theme.subtleText} size={44} /> : null}
      <Text
        color={theme.text}
        style={{ typography: "titleLarge", textAlign: "center" }}
        modifiers={[padding(0, icon ? 8 : 0, 0, 0)]}
      >
        {empty.title}
      </Text>
      {empty.description ? (
        <Text
          color={theme.mutedText}
          style={{ typography: "bodyMedium", textAlign: "center" }}
        >
          {empty.description}
        </Text>
      ) : null}
      {action ? (
        <Box
          contentAlignment="center"
          modifiers={[padding(0, 12, 0, 0), defaultMinSize({ minHeight: 48 })]}
        >
          {action.busy ? (
            <Box
              contentAlignment="center"
              modifiers={[
                defaultMinSize({ minWidth: 48, minHeight: 48 }),
                ...controlSemantics(action.title, action.testID),
              ]}
            >
              <Spinner edge={24} stroke={3} color={theme.text} />
            </Box>
          ) : (
            <Button
              onClick={action.onPress}
              shape={Shape.Pill({})}
              colors={{
                containerColor: theme.primary,
                contentColor: theme.primaryForeground,
                disabledContainerColor: theme.controlFill,
                disabledContentColor: theme.subtleText,
              }}
              contentPadding={{
                start: actionIcon ? 20 : 24,
                top: 10,
                end: 24,
                bottom: 10,
              }}
              modifiers={[
                defaultMinSize({ minHeight: 48 }),
                ...controlSemantics(action.title, action.testID),
              ]}
            >
              <Row
                verticalAlignment="center"
                horizontalArrangement={{ spacedBy: 8 }}
              >
                {actionIcon ? <Icon source={actionIcon} size={18} /> : null}
                <Text style={{ typography: "labelLarge", fontWeight: "600" }}>
                  {action.title}
                </Text>
              </Row>
            </Button>
          )}
        </Box>
      ) : null}
    </Column>
  );
}

/** Material 3 Expressive grouped list: section headers and segmented rows. */
export function NativeForm({
  sections,
  onRefresh,
  empty,
  loading,
  contentInsetBottom,
  testID,
}: NativeFormProps): React.JSX.Element {
  const { theme } = useTheme();
  const [refreshing, setRefreshing] = useState(false);
  const list = (
    <LazyColumn
      modifiers={[fillMaxSize(), background(theme.background)]}
      contentPadding={{ bottom: 24 + (contentInsetBottom ?? 0) }}
    >
      {sections.map((section, index) => (
        <FormSection key={section.id} section={section} first={!index} />
      ))}
    </LazyColumn>
  );
  return (
    <View
      style={{ flex: 1, backgroundColor: theme.background }}
      testID={testID}
    >
      <Host
        style={{ flex: 1 }}
        colorScheme={theme.scheme}
        seedColor={theme.seed}
        ignoreSafeAreaKeyboardInsets
      >
        {!sections.length && (loading || empty) ? (
          <Column
            horizontalAlignment="center"
            verticalArrangement="center"
            modifiers={[
              fillMaxSize(),
              background(theme.background),
              padding(32, 32, 32, 32),
            ]}
          >
            {loading || !empty ? (
              <CircularProgressIndicator
                color={theme.text}
                trackColor={TRANSPARENT}
              />
            ) : (
              <EmptyState empty={empty} />
            )}
          </Column>
        ) : onRefresh ? (
          <PullToRefreshBox
            isRefreshing={refreshing}
            onRefresh={() => {
              setRefreshing(true);
              void onRefresh().finally(() => {
                setRefreshing(false);
              });
            }}
            indicator={{ color: theme.text, containerColor: theme.raised }}
            modifiers={[fillMaxSize(), background(theme.background)]}
          >
            {list}
          </PullToRefreshBox>
        ) : (
          list
        )}
      </Host>
    </View>
  );
}
