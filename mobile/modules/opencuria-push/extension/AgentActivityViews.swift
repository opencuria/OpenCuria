import SwiftUI

/// What the views of one Live Activity update show, in words and symbols.
///
/// The first run leads: the server lists the ones that need the user first.
struct AgentActivityContent {
  /// nil when this device cannot read the state, for example because the
  /// account that started the activity has signed out.
  let state: AgentActivityState?
  /// No update arrived for longer than the server ever pauses, so nobody
  /// knows whether the agents still run.
  let isStale: Bool

  var lead: AgentActivityState.Run? { state?.runs.first }

  /// All runs, also those without a row.
  var count: Int { state?.hiddenCount(shown: 0) ?? 0 }

  /// The runs below the lead that fit into `lines`, one of which counts the
  /// rest if they do not all fit.
  func others(lines: Int) -> ArraySlice<AgentActivityState.Run> {
    guard let state else { return [] }
    return state.runs.dropFirst().prefix(count - 1 <= lines ? lines : lines - 1)
  }

  /// The runs `others(lines:)` leaves out.
  func hiddenCount(lines: Int) -> Int {
    state?.hiddenCount(shown: 1 + others(lines: lines).count) ?? 0
  }

  /// Opens the lead's chat; the app itself without one.
  var url: URL? { lead.flatMap { state?.link(to: $0) } ?? URL(string: "opencuria:///") }

  var look: AgentLook { lead.map { AgentLook($0.phase, isStale: isStale) } ?? .unknown }

  /// Progress of the lead while it works.
  var steps: AgentActivityState.Steps? {
    guard let lead, lead.phase == .running, !isStale else { return nil }
    return lead.steps
  }

  var title: String { lead?.title ?? "OpenCuria" }

  /// How the lead is doing.
  var statusText: String {
    guard let lead else { return "Open the app to see your agents" }
    return status(of: lead)
  }

  var subtitle: String {
    guard let lead, !lead.workspaceName.isEmpty else { return statusText }
    return "\(statusText) · \(lead.workspaceName)"
  }

  func status(of run: AgentActivityState.Run) -> String {
    switch run.phase {
    case .running where isStale:
      guard let seen = state?.updatedAt else { return "No connection" }
      return "Last seen \(seen.formatted(date: .omitted, time: .shortened))"
    case .running:
      guard let steps = run.steps else { return "Working" }
      return "Step \(min(steps.done + 1, steps.total)) of \(steps.total)"
    case .waitingForApproval: return "Needs your approval"
    case .waitingForInput: return "Has a question"
    case .completed: return "Finished"
    case .error: return "Failed"
    case .interrupted: return "Stopped"
    }
  }
}

/// A phase's symbol and color, legible on light and dark backgrounds.
struct AgentLook: Equatable {
  /// An SF Symbol; nil is the OpenCuria mark.
  let symbol: String?
  let tint: Color

  static let unknown = AgentLook(symbol: nil, tint: .secondary)

  private init(symbol: String?, tint: Color) {
    self.symbol = symbol
    self.tint = tint
  }

  init(_ phase: AgentActivityState.Phase, isStale: Bool = false) {
    switch phase {
    case .running: self.init(symbol: nil, tint: isStale ? .secondary : .agent)
    case .waitingForApproval: self.init(symbol: "hand.raised.fill", tint: .attention)
    case .waitingForInput: self.init(symbol: "questionmark.bubble.fill", tint: .attention)
    case .completed: self.init(symbol: "checkmark", tint: .success)
    case .error: self.init(symbol: "exclamationmark", tint: .red)
    case .interrupted: self.init(symbol: "stop.fill", tint: .secondary)
    }
  }
}

extension Color {
  /// The brand's violet, lighter on dark backgrounds.
  static let agent = adaptive(
    light: UIColor(red: 0.36, green: 0.29, blue: 0.84, alpha: 1),
    dark: UIColor(red: 0.65, green: 0.60, blue: 1, alpha: 1))
  // The system's orange and green are too pale to read on white.
  static let attention = adaptive(
    light: UIColor(red: 0.77, green: 0.33, blue: 0, alpha: 1), dark: .systemOrange)
  static let success = adaptive(
    light: UIColor(red: 0, green: 0.54, blue: 0.20, alpha: 1), dark: .systemGreen)

  private static func adaptive(light: UIColor, dark: UIColor) -> Color {
    Color(UIColor { $0.userInterfaceStyle == .dark ? dark : light })
  }
}

// MARK: - Cards

/// Lock Screen, StandBy and the banner on devices without a Dynamic Island.
/// iOS cuts off what is higher than 160 points, so the text size is limited.
struct AgentLockScreenCard: View {
  let content: AgentActivityContent

  var body: some View {
    VStack(alignment: .leading, spacing: 12) {
      HStack(spacing: 12) {
        AgentBadge(look: content.look, steps: nil, size: 42)
        AgentHeadline(content: content)
        Spacer(minLength: 0)
        AgentTrailing(content: content, size: .large)
      }
      if let steps = content.steps {
        AgentStepsBar(steps: steps)
      }
      AgentOthers(content: content, lines: 2)
    }
    .padding(14)
    .dynamicTypeSize(...DynamicTypeSize.xLarge)
  }
}

/// Apple Watch's Smart Stack and the CarPlay Dashboard: one glance, no links.
/// The smallest watch has room for two lines.
struct AgentSmallCard: View {
  let content: AgentActivityContent

  var body: some View {
    VStack(alignment: .leading, spacing: 2) {
      HStack(spacing: 6) {
        AgentGlyph(look: content.look, steps: content.steps, size: 20)
        Text(content.title)
          .font(.headline)
        Spacer(minLength: 0)
        if content.count > 1 {
          Text("+\(content.count - 1)")
            .font(.caption.weight(.medium))
            .foregroundStyle(.secondary)
        }
      }
      HStack(spacing: 6) {
        Text(content.statusText)
        Spacer(minLength: 0)
        if content.lead?.phase.needsUser != true {
          AgentTrailing(content: content, size: .compact)
        }
      }
      .font(.subheadline.weight(.medium))
      .foregroundStyle(.secondary)
    }
    .lineLimit(1)
    .minimumScaleFactor(0.8)
    .padding(.horizontal, 12)
    .padding(.vertical, 8)
    .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .leading)
    .dynamicTypeSize(...DynamicTypeSize.large)
    .accessibilityElement(children: .combine)
  }
}

/// The expanded Dynamic Island below the camera, 160 points high at most.
struct AgentIslandDetails: View {
  let content: AgentActivityContent

  var body: some View {
    VStack(alignment: .leading, spacing: 10) {
      AgentHeadline(content: content)
      if let steps = content.steps {
        AgentStepsBar(steps: steps)
      }
      AgentOthers(content: content, lines: 1)
    }
    // The island's round corners would cut off the ends of a bar at the bottom.
    .padding(.bottom, content.steps != nil && content.count == 1 ? 6 : 0)
    .frame(maxWidth: .infinity, alignment: .leading)
    .dynamicTypeSize(...DynamicTypeSize.large)
  }
}

// MARK: - Parts

private struct AgentHeadline: View {
  let content: AgentActivityContent

  var body: some View {
    VStack(alignment: .leading, spacing: 2) {
      Text(content.title)
        .font(.headline)
        .foregroundStyle(.primary)
      Text(content.subtitle)
        .font(.subheadline.weight(.medium))
        .foregroundStyle(.secondary)
    }
    .lineLimit(1)
  }
}

/// The runs below the lead, each opening its own chat.
private struct AgentOthers: View {
  let content: AgentActivityContent
  let lines: Int

  var body: some View {
    if content.count > 1 {
      VStack(alignment: .leading, spacing: 8) {
        ForEach(content.others(lines: lines)) { run in
          if let url = content.state?.link(to: run) {
            Link(destination: url) { row(run) }
          }
        }
        if content.hiddenCount(lines: lines) > 0 {
          Text("+\(content.hiddenCount(lines: lines)) more")
            .font(.footnote.weight(.medium))
            .foregroundStyle(.secondary)
        }
      }
    }
  }

  /// In colors of its own: a link shows `.primary` and `.secondary` in its tint.
  private func row(_ run: AgentActivityState.Run) -> some View {
    HStack(spacing: 8) {
      AgentGlyph(
        look: AgentLook(run.phase, isStale: content.isStale), steps: nil, size: 18)
      Text(run.title)
        .foregroundStyle(Color.primary)
      Spacer(minLength: 8)
      Text(content.status(of: run))
        .foregroundStyle(Color.secondary)
        .layoutPriority(1)
    }
    .font(.footnote.weight(.medium))
    .lineLimit(1)
  }
}

/// The lead's state at the trailing edge: how long it has been working, a
/// call to act, or how long it took.
struct AgentTrailing: View {
  enum Size { case compact, large }

  @Environment(\.isLuminanceReduced) private var isDimmed
  @Environment(\.colorScheme) private var colorScheme
  let content: AgentActivityContent
  let size: Size

  var body: some View {
    if let lead = content.lead {
      switch lead.phase {
      case .running:
        if !content.isStale, let startedAt = lead.startedAt {
          AgentTimer(startedAt: startedAt)
            .font(size == .large ? .title3.weight(.medium) : compactFont)
            .foregroundStyle(content.look.tint)
        }
      case .waitingForApproval, .waitingForInput:
        callToAct(lead.phase == .waitingForApproval ? "Review" : "Answer")
      case .completed, .error, .interrupted:
        if let duration = duration(of: lead) {
          Text(duration)
            .font(size == .large ? .callout.weight(.medium) : compactFont)
            .monospacedDigit()
            .foregroundStyle(.secondary)
        }
      }
    }
  }

  private var compactFont: Font { .footnote.weight(.semibold) }

  @ViewBuilder
  private func callToAct(_ text: String) -> some View {
    if size == .large {
      Text(text)
        .font(.subheadline.weight(.semibold))
        .foregroundStyle(
          isDimmed ? content.look.tint : colorScheme == .dark ? .black : .white)
        .padding(.horizontal, 12)
        .padding(.vertical, 6)
        .background { capsule }
        .fixedSize()
    } else {
      Text(text)
        .font(compactFont)
        .foregroundStyle(content.look.tint)
    }
  }

  /// An outline on a dimmed Always-On display, which filled shapes light up.
  @ViewBuilder private var capsule: some View {
    if isDimmed {
      Capsule().strokeBorder(content.look.tint, lineWidth: 1)
    } else {
      Capsule().fill(content.look.tint)
    }
  }

  private func duration(of run: AgentActivityState.Run) -> String? {
    guard let startedAt = run.startedAt, let finishedAt = run.finishedAt,
      finishedAt >= startedAt
    else { return nil }
    let seconds = Int(finishedAt.timeIntervalSince(startedAt))
    if seconds < 60 { return "\(max(seconds, 1))s" }
    if seconds < 3600 { return "\(seconds / 60)m" }
    return "\(seconds / 3600)h \(seconds % 3600 / 60)m"
  }
}

/// The compact trailing side, or the number of agents where iOS leaves only a
/// circle: in landscape and next to another app's activity.
struct AgentCompactTrailing: View {
  let content: AgentActivityContent

  var body: some View {
    #if compiler(>=6.4)
      if #available(iOS 27.0, iOSApplicationExtension 27.0, *) {
        WidthAware(content: content)
      } else {
        fitting
      }
    #else
      fitting
    #endif
  }

  private var fitting: some View {
    ViewThatFits(in: .horizontal) {
      AgentTrailing(content: content, size: .compact)
      AgentCount(content: content)
    }
  }

  #if compiler(>=6.4)
    @available(iOS 27.0, iOSApplicationExtension 27.0, *)
    private struct WidthAware: View {
      @Environment(\.isDynamicIslandLimitedInWidth) private var isLimited
      let content: AgentActivityContent

      var body: some View {
        if isLimited {
          AgentCount(content: content)
        } else {
          AgentTrailing(content: content, size: .compact)
        }
      }
    }
  #endif
}

private struct AgentCount: View {
  let content: AgentActivityContent

  var body: some View {
    if content.count > 0 {
      Text("\(content.count)")
        .font(.footnote.weight(.semibold))
        .monospacedDigit()
        .foregroundStyle(content.look.tint)
        .frame(maxWidth: 28, maxHeight: 28)
    }
  }
}

/// Counts up by itself. A timer text takes all the width it is offered, so
/// it is laid over the widest text it shows before the next update.
struct AgentTimer: View {
  let startedAt: Date

  var body: some View {
    // The server repeats the state every 20 minutes, before the hour is full.
    let isShort = Date.now.timeIntervalSince(startedAt) < 35 * 60
    Text(isShort ? "00:00" : "0:00:00")
      .monospacedDigit()
      .lineLimit(1)
      .hidden()
      .overlay(alignment: .trailing) {
        Text(
          timerInterval: startedAt...startedAt.addingTimeInterval(7 * 24 * 3600),
          countsDown: false
        )
        .monospacedDigit()
        .multilineTextAlignment(.trailing)
        .lineLimit(1)
        .minimumScaleFactor(0.6)
      }
  }
}

/// A phase's symbol on a soft disc, or the OpenCuria mark with the progress
/// around it.
struct AgentBadge: View {
  @Environment(\.isLuminanceReduced) private var isDimmed
  let look: AgentLook
  let steps: AgentActivityState.Steps?
  let size: CGFloat

  var body: some View {
    ZStack {
      if look.symbol != nil {
        Circle().fill(look.tint.opacity(isDimmed ? 0.1 : 0.2))
      }
      if let steps {
        AgentRing(steps: steps, tint: look.tint, width: size / 14)
      }
      AgentSymbol(look: look, size: size * (look.symbol == nil && steps == nil ? 0.76 : 0.5))
    }
    .frame(width: size, height: size)
    .accessibilityHidden(true)
  }
}

/// A phase's symbol where a disc is too heavy: compact and minimal Dynamic
/// Island and list rows.
struct AgentGlyph: View {
  let look: AgentLook
  let steps: AgentActivityState.Steps?
  let size: CGFloat

  var body: some View {
    ZStack {
      if let steps {
        AgentRing(steps: steps, tint: look.tint, width: size / 9)
        AgentSymbol(look: look, size: size * 0.52)
      } else {
        AgentSymbol(look: look, size: size * 0.82)
      }
    }
    .frame(width: size, height: size)
  }
}

private struct AgentSymbol: View {
  let look: AgentLook
  let size: CGFloat

  var body: some View {
    if let symbol = look.symbol {
      Image(systemName: symbol)
        .resizable()
        .scaledToFit()
        .fontWeight(.bold)
        .foregroundStyle(look.tint)
        .frame(width: size * 0.9, height: size * 0.9)
    } else {
      OpenCuriaMark(tint: look.tint)
        .frame(width: size, height: size * 34 / 28)
    }
  }
}

private struct AgentRing: View {
  let steps: AgentActivityState.Steps
  let tint: Color
  let width: CGFloat

  var body: some View {
    ZStack {
      Circle().stroke(tint.opacity(0.25), lineWidth: width)
      Circle()
        .trim(from: 0, to: steps.fraction)
        .stroke(tint, style: StrokeStyle(lineWidth: width, lineCap: .round))
        .rotationEffect(.degrees(-90))
    }
    .padding(width / 2)
  }
}

/// The to-do list as one segment per step, or one bar when there are many.
struct AgentStepsBar: View {
  let steps: AgentActivityState.Steps

  var body: some View {
    Group {
      if steps.total <= 12 {
        HStack(spacing: 4) {
          ForEach(0..<steps.total, id: \.self) { step in
            Capsule().fill(Color.agent.opacity(opacity(of: step)))
          }
        }
      } else {
        GeometryReader { bounds in
          Capsule().fill(Color.agent.opacity(0.25))
          Capsule().fill(Color.agent)
            .frame(width: max(5, bounds.size.width * steps.fraction))
        }
      }
    }
    .frame(height: 5)
    .accessibilityHidden(true)
  }

  /// Done, under way, or still to come.
  private func opacity(of step: Int) -> Double {
    if step < steps.done { return 1 }
    return step == steps.done ? 0.5 : 0.2
  }
}

/// The OpenCuria mark (`brand/opencuria-logo.svg`) in shades of one color.
struct OpenCuriaMark: View {
  let tint: Color

  /// The facets as corners of the 28 × 34 mark around its center.
  private static let facets: [(points: [CGPoint], shade: Double)] = {
    let center = CGPoint(x: 14, y: 17)
    let corners = [
      CGPoint(x: 0, y: 8), CGPoint(x: 14, y: 0), CGPoint(x: 28, y: 8),
      CGPoint(x: 28, y: 26), CGPoint(x: 14, y: 34), CGPoint(x: 0, y: 26),
    ]
    // Lit from the upper right, like the app icon.
    let shades = [0.8, 1, 0.75, 0.5, 0.35, 0.55]
    return corners.indices.map { index in
      ([center, corners[index], corners[(index + 1) % corners.count]], shades[index])
    }
  }()

  var body: some View {
    Canvas { context, size in
      let scale = min(size.width / 28, size.height / 34)
      context.translateBy(
        x: (size.width - 28 * scale) / 2, y: (size.height - 34 * scale) / 2)
      context.scaleBy(x: scale, y: scale)
      for facet in Self.facets {
        var path = Path()
        path.addLines(facet.points)
        path.closeSubpath()
        context.fill(path, with: .color(tint.opacity(facet.shade)))
      }
    }
    .accessibilityHidden(true)
  }
}
