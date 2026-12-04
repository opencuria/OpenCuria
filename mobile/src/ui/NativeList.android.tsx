import React, { useState } from "react";
import {
  DropdownMenu,
  Host,
  IconButton,
  Icon,
  LazyColumn,
  ListItem,
  Row,
  Text,
  TextButton,
  CircularProgressIndicator,
} from "@expo/ui/jetpack-compose";
import {
  clickable,
  fillMaxSize,
  fillMaxWidth,
  padding,
  semantics,
  size,
  weight,
} from "@expo/ui/jetpack-compose/modifiers";
import type {
  NativeListProps,
  NativeListRow,
  NativeListSection,
} from "./NativeList.types";
import { useTheme, type OpenCuriaTheme } from "./theme";
import checkIcon from "../../assets/native-icons/check.xml";
import expandLessIcon from "../../assets/native-icons/expand-less.xml";
import expandMoreIcon from "../../assets/native-icons/expand-more.xml";
import moreVertIcon from "../../assets/native-icons/more-vert.xml";
import { ActionMenuItem } from "./ActionMenuItem.android";

const TRANSPARENT = "#00000000";

/** Ink icon buttons; the content color also tints the ripple. */
function iconButtonColors(theme: OpenCuriaTheme) {
  return {
    containerColor: TRANSPARENT,
    contentColor: theme.text,
    disabledContainerColor: TRANSPARENT,
    disabledContentColor: theme.subtleText,
  };
}

/** The overflow menu of a row. */
function RowActions({ row }: { row: NativeListRow }): React.JSX.Element | null {
  const [expanded, setExpanded] = useState(false);
  const { theme } = useTheme();
  if (!row.actions?.length) return null;
  return (
    <DropdownMenu
      expanded={expanded}
      color={theme.raised}
      onDismissRequest={() => {
        setExpanded(false);
      }}
    >
      <DropdownMenu.Trigger>
        <IconButton
          onClick={() => {
            setExpanded(true);
          }}
          colors={iconButtonColors(theme)}
          modifiers={[
            semantics({ contentDescription: `Actions for ${row.title}` }),
          ]}
        >
          <Icon source={moreVertIcon} size={24} />
        </IconButton>
      </DropdownMenu.Trigger>
      <DropdownMenu.Items>
        {row.actions.map((action) => (
          <ActionMenuItem
            key={action.id}
            action={action}
            onSelect={(id) => {
              setExpanded(false);
              row.onAction?.(id);
            }}
          />
        ))}
      </DropdownMenu.Items>
    </DropdownMenu>
  );
}

/** A spinner while the row works, a checkmark when it is selected. */
function RowStatus({
  busy,
  selected,
}: {
  busy: boolean | undefined;
  selected: boolean | undefined;
}): React.JSX.Element | null {
  const { theme } = useTheme();
  if (busy)
    return (
      <CircularProgressIndicator
        color={theme.mutedText}
        strokeWidth={2}
        modifiers={[size(18, 18)]}
      />
    );
  if (selected) return <Icon source={checkIcon} tint={theme.text} size={18} />;
  return null;
}

function ListRow({ row }: { row: NativeListRow }): React.JSX.Element {
  const { theme } = useTheme();
  return (
    <ListItem
      colors={{
        containerColor: row.selected ? theme.controlFill : TRANSPARENT,
        contentColor: row.disabled ? theme.subtleText : theme.text,
        supportingContentColor: theme.mutedText,
        leadingContentColor: theme.text,
        trailingContentColor: theme.text,
      }}
      modifiers={[
        fillMaxWidth(),
        semantics({
          contentDescription: [row.title, row.subtitle]
            .filter(Boolean)
            .join(", "),
        }),
        ...(row.onPress && !row.disabled ? [clickable(row.onPress)] : []),
      ]}
    >
      <ListItem.HeadlineContent>
        <Text style={{ fontWeight: row.unread ? "600" : "400" }}>
          {row.title}
        </Text>
      </ListItem.HeadlineContent>
      {row.subtitle ? (
        <ListItem.SupportingContent>
          <Text>{row.subtitle}</Text>
        </ListItem.SupportingContent>
      ) : null}
      <ListItem.TrailingContent>
        <Row verticalAlignment="center">
          <RowStatus busy={row.busy} selected={row.selected} />
          <RowActions row={row} />
        </Row>
      </ListItem.TrailingContent>
    </ListItem>
  );
}

/** A workspace heading: opens the workspace, shows work, folds its chats. */
function SectionHeader({
  section,
}: {
  section: NativeListSection;
}): React.JSX.Element {
  const { theme } = useTheme();
  const title = section.title ?? "";
  return (
    <Row
      verticalAlignment="center"
      modifiers={[fillMaxWidth(), padding(8, 4, 8, 4)]}
    >
      {section.onPress ? (
        <TextButton
          onClick={section.onPress}
          colors={{ containerColor: TRANSPARENT, contentColor: theme.text }}
          modifiers={[
            weight(1),
            semantics({ contentDescription: `Open workspace ${title}` }),
          ]}
        >
          <Row modifiers={[fillMaxWidth()]}>
            <Text color={theme.text} style={{ fontWeight: "600" }}>
              {title}
            </Text>
          </Row>
        </TextButton>
      ) : (
        <Text
          color={theme.text}
          modifiers={[weight(1), padding(8, 8, 8, 8)]}
          style={{ fontWeight: "600" }}
        >
          {title}
        </Text>
      )}
      <RowStatus busy={section.busy} selected={false} />
      {section.onExpandedChange ? (
        <IconButton
          onClick={() => section.onExpandedChange?.(!section.expanded)}
          colors={iconButtonColors(theme)}
          modifiers={[
            semantics({
              contentDescription: `${section.expanded ? "Collapse" : "Expand"} workspace ${title}`,
            }),
          ]}
        >
          <Icon
            source={section.expanded ? expandLessIcon : expandMoreIcon}
            size={24}
          />
        </IconButton>
      ) : null}
    </Row>
  );
}

/** Material LazyColumn/ListItem own rows and their native interaction feedback. */
export function NativeList({ sections }: NativeListProps): React.JSX.Element {
  const { theme } = useTheme();
  return (
    <Host
      style={{ flex: 1 }}
      colorScheme={theme.scheme}
      seedColor={theme.seed}
      ignoreSafeAreaKeyboardInsets
    >
      <LazyColumn modifiers={[fillMaxSize()]} contentPadding={{ bottom: 16 }}>
        {sections.flatMap((section) => [
          ...(section.title
            ? [<SectionHeader key={`${section.id}-header`} section={section} />]
            : []),
          ...(section.expanded === false
            ? []
            : section.rows.map((row) => <ListRow key={row.id} row={row} />)),
        ])}
      </LazyColumn>
    </Host>
  );
}
