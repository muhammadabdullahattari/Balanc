export type PiloMood =
  | "idle"
  | "listening"
  | "thinking"
  | "talking"
  | "happy"
  | "confused";

interface PiloAvatarProps {
  mood?: PiloMood;
  size?: number;
  className?: string;
}

/**
 * Pilo — LedgerPilot's animated ledger-owl mascot.
 * Rendered as lightweight inline SVG using LedgerPilot's oxblood (#6b1d28),
 * warm saffron (#f0b43c) and cream (#fdf8ee) palette.
 */
export function PiloAvatar({
  mood = "idle",
  size = 48,
  className = "",
}: PiloAvatarProps) {
  return (
    <svg
      width={size}
      height={size}
      viewBox="0 0 64 64"
      fill="none"
      xmlns="http://www.w3.org/2000/svg"
      className={`pilo-avatar pilo-mood-${mood} ${className}`.trim()}
      aria-hidden="true"
    >
      {/* Subtle ground shadow */}
      <ellipse
        cx="32"
        cy="59.5"
        rx="16"
        ry="2.5"
        fill="rgba(42, 12, 17, 0.22)"
        className="pilo-shadow"
      />

      <g className="pilo-body-group">
        {/* Ear tufts */}
        <path
          d="M16 20 L12 10 L23 15 Z"
          fill="#5a1721"
          stroke="#3e0f16"
          strokeWidth="1.2"
          strokeLinejoin="round"
        />
        <path
          d="M48 20 L52 10 L41 15 Z"
          fill="#5a1721"
          stroke="#3e0f16"
          strokeWidth="1.2"
          strokeLinejoin="round"
        />

        {/* Wings */}
        <ellipse
          cx="12.5"
          cy="38"
          rx="5.5"
          ry="10.5"
          transform="rotate(14 12.5 38)"
          fill="#52141e"
          className="pilo-wing-left"
        />
        <ellipse
          cx="51.5"
          cy="38"
          rx="5.5"
          ry="10.5"
          transform="rotate(-14 51.5 38)"
          fill="#52141e"
          className="pilo-wing-right"
        />

        {/* Main rounded owl body */}
        <rect
          x="13"
          y="13"
          width="38"
          height="42"
          rx="19"
          fill="#6b1d28"
          stroke="#461119"
          strokeWidth="1.4"
        />

        {/* Cream belly */}
        <path
          d="M21 38 C21 31 43 31 43 38 L43 46 C43 52 38 54 32 54 C26 54 21 52 21 46 Z"
          fill="#fdf8ee"
        />

        {/* Mini saffron ledger badge on belly */}
        <rect
          x="26.5"
          y="40.5"
          width="11"
          height="9"
          rx="2"
          fill="#f0b43c"
          stroke="#8c5a0b"
          strokeWidth="0.9"
        />
        <line
          x1="29"
          y1="43.5"
          x2="35"
          y2="43.5"
          stroke="#5a1721"
          strokeWidth="1.1"
          strokeLinecap="round"
        />
        <line
          x1="29"
          y1="46.5"
          x2="33.5"
          y2="46.5"
          stroke="#5a1721"
          strokeWidth="1.1"
          strokeLinecap="round"
        />

        {/* Facial disc */}
        <circle cx="24" cy="27" r="7.5" fill="#fdf8ee" />
        <circle cx="40" cy="27" r="7.5" fill="#fdf8ee" />

        {/* Round scholar glasses */}
        <circle
          cx="24"
          cy="27"
          r="7.8"
          stroke="#f0b43c"
          strokeWidth="1.8"
          fill="none"
        />
        <circle
          cx="40"
          cy="27"
          r="7.8"
          stroke="#f0b43c"
          strokeWidth="1.8"
          fill="none"
        />
        <line
          x1="31.8"
          y1="27"
          x2="32.2"
          y2="27"
          stroke="#f0b43c"
          strokeWidth="2"
          strokeLinecap="round"
        />

        {/* Eyes by mood */}
        {mood === "happy" ? (
          <g
            stroke="#2a0c11"
            strokeWidth="2.2"
            strokeLinecap="round"
            fill="none"
          >
            <path d="M20.5 27.5 Q24 23 27.5 27.5" />
            <path d="M36.5 27.5 Q40 23 43.5 27.5" />
          </g>
        ) : (
          <g className="pilo-eyes">
            <circle
              cx={mood === "thinking" ? 25.2 : 24}
              cy={mood === "thinking" ? 25.8 : 27}
              r={mood === "listening" ? 3.5 : 3}
              fill="#2a0c11"
            />
            <circle
              cx={mood === "thinking" ? 41.2 : 40}
              cy={mood === "thinking" ? 25.8 : 27}
              r={mood === "listening" ? 3.5 : 3}
              fill="#2a0c11"
            />
            {/* Eye shine */}
            <circle
              cx={mood === "thinking" ? 26.2 : 25.1}
              cy={mood === "thinking" ? 24.7 : 25.8}
              r="1.1"
              fill="#ffffff"
            />
            <circle
              cx={mood === "thinking" ? 42.2 : 41.1}
              cy={mood === "thinking" ? 24.7 : 25.8}
              r="1.1"
              fill="#ffffff"
            />
            {mood === "confused" && (
              <path
                d="M36 22.5 L44 24.2"
                stroke="#6b1d28"
                strokeWidth="1.6"
                strokeLinecap="round"
              />
            )}
          </g>
        )}

        {/* Warm cheeks when happy or talking */}
        {(mood === "happy" || mood === "talking") && (
          <g fill="#f59e0b" opacity="0.32">
            <ellipse cx="18.5" cy="31.5" rx="2.3" ry="1.3" />
            <ellipse cx="45.5" cy="31.5" rx="2.3" ry="1.3" />
          </g>
        )}

        {/* Beak */}
        <path
          d="M29.2 31.2 L34.8 31.2 L32 35.6 Z"
          fill="#f0b43c"
          stroke="#9c650a"
          strokeWidth="0.9"
          strokeLinejoin="round"
          className="pilo-beak"
        />

        {/* Little feet */}
        <path
          d="M25 54.5 L23.5 57.5 M26.5 54.5 L26.5 57.8 M28 54.5 L29 57.2"
          stroke="#f0b43c"
          strokeWidth="1.7"
          strokeLinecap="round"
        />
        <path
          d="M36 54.5 L35 57.2 M37.5 54.5 L37.5 57.8 M39 54.5 L40.5 57.5"
          stroke="#f0b43c"
          strokeWidth="1.7"
          strokeLinecap="round"
        />
      </g>

      {/* Thinking sparkles */}
      {mood === "thinking" && (
        <g className="pilo-sparkle" fill="#f0b43c">
          <circle cx="54" cy="11" r="2.2" />
          <circle cx="58.5" cy="17" r="1.4" />
          <circle cx="50" cy="6.5" r="1.4" />
        </g>
      )}

      {/* Happy star */}
      {mood === "happy" && (
        <path
          className="pilo-sparkle"
          d="M55 8 L56.4 11.2 L59.8 11.6 L57.2 13.8 L58 17.2 L55 15.4 L52 17.2 L52.8 13.8 L50.2 11.6 L53.6 11.2 Z"
          fill="#f0b43c"
        />
      )}

      {/* Confused question badge */}
      {mood === "confused" && (
        <g>
          <circle cx="54.5" cy="12" r="6" fill="#f0b43c" />
          <text
            x="54.5"
            y="15.2"
            textAnchor="middle"
            fontSize="9"
            fontWeight="800"
            fill="#461119"
          >
            ?
          </text>
        </g>
      )}
    </svg>
  );
}
