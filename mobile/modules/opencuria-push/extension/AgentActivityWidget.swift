import ActivityKit
import SwiftUI
import WidgetKit

/// The Live Activity in every presentation: Lock Screen, StandBy, Dynamic
/// Island, Apple Watch and CarPlay. The config plugin
/// (`plugins/withNotificationServiceExtension.js`) compiles it into
/// expo-widgets' extension in place of that package's JavaScript layouts.
struct AgentActivityWidget: Widget {
  var body: some WidgetConfiguration {
    ActivityConfiguration(for: LiveActivityAttributes.self) { context in
      let content = AgentActivityContent(context)
      AgentActivityCard(content: content)
        .widgetURL(content.url)
    } dynamicIsland: { context in
      island(AgentActivityContent(context))
    }
    .supplementsWatchAndCarPlay()
  }

  private func island(_ content: AgentActivityContent) -> DynamicIsland {
    DynamicIsland {
      DynamicIslandExpandedRegion(.leading) {
        AgentBadge(look: content.look, steps: content.steps, size: 38)
      }
      DynamicIslandExpandedRegion(.trailing) {
        AgentTrailing(content: content, size: .large)
          .frame(maxHeight: .infinity)
      }
      DynamicIslandExpandedRegion(.bottom) {
        AgentIslandDetails(content: content)
      }
    } compactLeading: {
      AgentGlyph(look: content.look, steps: content.steps, size: 22)
        .padding(.leading, 1)
        .accessibilityLabel(content.statusText)
    } compactTrailing: {
      AgentCompactTrailing(content: content)
        .padding(.trailing, 1)
    } minimal: {
      AgentGlyph(look: content.look, steps: content.steps, size: 22)
        .accessibilityLabel(content.statusText)
    }
    // Clear of the island's round corners.
    .contentMargins(.horizontal, 25, for: .expanded)
    .widgetURL(content.url)
    .keylineTint(content.look.tint)
  }
}

extension WidgetConfiguration {
  /// iOS 18 shows the activity on Apple Watch and, from iOS 26 on, in CarPlay
  /// with the layout for the small family.
  fileprivate func supplementsWatchAndCarPlay() -> some WidgetConfiguration {
    if #available(iOSApplicationExtension 18.0, *) {
      return supplementalActivityFamilies([.small, .medium])
    } else {
      return self
    }
  }
}

extension AgentActivityContent {
  fileprivate init(_ context: ActivityViewContext<LiveActivityAttributes>) {
    self.init(
      state: AgentActivityState.decode(props: context.state.props),
      isStale: context.isStale
    )
  }
}

/// The Lock Screen card, or the small one on Apple Watch and in CarPlay.
private struct AgentActivityCard: View {
  let content: AgentActivityContent

  var body: some View {
    if #available(iOSApplicationExtension 18.0, *) {
      FamilyCard(content: content)
    } else {
      AgentLockScreenCard(content: content)
    }
  }

  @available(iOSApplicationExtension 18.0, *)
  private struct FamilyCard: View {
    @Environment(\.activityFamily) private var family
    let content: AgentActivityContent

    var body: some View {
      if family == .small {
        AgentSmallCard(content: content)
      } else {
        AgentLockScreenCard(content: content)
      }
    }
  }
}
