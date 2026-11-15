// Animated explainer video: one storyboard scene per Sequence, driven entirely by input props
// (written by app/services/motion_video.py). Pictures and audio come from --public-dir.
import React from 'react';
import {
  AbsoluteFill,
  Audio,
  Easing,
  Img,
  Sequence,
  interpolate,
  spring,
  staticFile,
  useCurrentFrame,
} from 'remotion';

export type Caption = {start: number; end: number; text: string};
export type Scene = {
  id: number;
  type: string;
  from: number; // frames
  frames: number;
  headline?: string;
  text?: string;
  image?: string;
  icon?: string;
  source?: string;
  data?: Record<string, any>;
  credit?: string; // licence credit of a real photo
};
export type ExplainerProps = {
  fps: number;
  durationInFrames: number;
  scenes: Scene[];
  captions: Caption[];
  voice: string;
  bgm?: string;
  bgmVolume?: number;
  sfx?: {from: number; file: string; volume: number}[];
};

const FONT = '"Noto Sans CJK SC", "Noto Sans CJK TC", "Noto Color Emoji", sans-serif';
const ACCENT = '#FFC233';
const RED = '#FF4D4F';
const GREEN = '#2ECC71';
const BLUE = '#4EA8FF';
const PURPLE = '#B07CFF';
const MUTED = '#9fb3d9';
const PALETTE = [ACCENT, BLUE, PURPLE, GREEN, RED];
const clamp = {extrapolateLeft: 'clamp', extrapolateRight: 'clamp'} as const;
const FPS = 30;

const toneColor = (tone?: string) => (tone === 'down' ? RED : tone === 'up' ? GREEN : ACCENT);
// Font size that keeps a line of Chinese text inside the frame.
// Width in "Chinese character" units: Latin letters, digits and spaces are about 0.6 of one
// (English versions for TikTok, 2026-10-28; Chinese lines are unchanged)
const units = (text: string | undefined) =>
  Array.from(text || '').reduce((n, c) => n + ((c.codePointAt(0) || 0) < 0x2e80 ? 0.6 : 1), 0);
const fit = (text: string | undefined, max: number, width = 940) =>
  Math.max(44, Math.min(max, Math.floor(width / Math.max(1, units(text)))));

// ---------- frame-wide layers ----------

const Background: React.FC = () => {
  const frame = useCurrentFrame();
  return (
    <AbsoluteFill style={{background: 'radial-gradient(circle at 30% 18%, #22324f 0%, #0b1020 62%, #05070f 100%)'}}>
      <AbsoluteFill
        style={{
          backgroundImage:
            'linear-gradient(rgba(255,255,255,0.045) 2px, transparent 2px),' +
            'linear-gradient(90deg, rgba(255,255,255,0.045) 2px, transparent 2px)',
          backgroundSize: '120px 120px',
          backgroundPosition: `0px ${(frame * 0.8) % 120}px`,
        }}
      />
    </AbsoluteFill>
  );
};

const Progress: React.FC<{total: number}> = ({total}) => {
  const frame = useCurrentFrame();
  return (
    <div style={{position: 'absolute', top: 0, left: 0, height: 10, width: `${(frame / total) * 100}%`, background: ACCENT, opacity: 0.85}} />
  );
};

const Captions: React.FC<{captions: Caption[]}> = ({captions}) => {
  const frame = useCurrentFrame();
  const t = frame / FPS;
  const cue = captions.find((c) => t >= c.start && t < c.end);
  if (!cue) return null;
  const s = spring({frame: (t - cue.start) * FPS, fps: FPS, config: {damping: 18}});
  return (
    <AbsoluteFill style={{justifyContent: 'flex-end', alignItems: 'center', paddingBottom: 250}}>
      <div
        style={{
          fontFamily: FONT, fontSize: cue.text.length > 14 ? 58 : 66, fontWeight: 800, color: 'white',
          textAlign: 'center', padding: '16px 40px', borderRadius: 22, background: 'rgba(0,0,0,0.55)',
          maxWidth: 960, textWrap: 'balance', opacity: s, transform: `translateY(${(1 - s) * 24}px)`,
        }}
      >
        {cue.text}
      </div>
    </AbsoluteFill>
  );
};

// Soft fade and settle at the start of every scene, fade at the end.
const SceneShell: React.FC<{frames: number; children: React.ReactNode}> = ({frames, children}) => {
  const frame = useCurrentFrame();
  const opacity = interpolate(frame, [0, 7, frames - 6, frames], [0, 1, 1, 0], clamp);
  const scale = interpolate(frame, [0, 12], [1.04, 1], {...clamp, easing: Easing.out(Easing.cubic)});
  return <AbsoluteFill style={{opacity, transform: `scale(${scale})`, fontFamily: FONT}}>{children}</AbsoluteFill>;
};

const Center: React.FC<{children: React.ReactNode}> = ({children}) => (
  <AbsoluteFill style={{justifyContent: 'center', alignItems: 'center', padding: '0 70px 360px'}}>{children}</AbsoluteFill>
);

const Headline: React.FC<{text?: string; color?: string; size?: number}> = ({text, color = 'white', size = 96}) => {
  const frame = useCurrentFrame();
  if (!text) return null;
  const s = spring({frame, fps: FPS, config: {damping: 14}});
  return (
    <div
      style={{
        fontSize: fit(text, size), fontWeight: 900, color, textAlign: 'center', marginBottom: 56,
        textWrap: 'balance', lineHeight: 1.2, opacity: s, transform: `translateY(${(1 - s) * -50}px)`,
      }}
    >
      {text}
    </div>
  );
};

// text arrives with its own prefix (来源：/ Source:) from motion_video.render
const Source: React.FC<{text?: string}> = ({text}) =>
  text ? (
    <div style={{position: 'absolute', bottom: 440, width: '100%', textAlign: 'center', fontSize: 32, color: 'rgba(255,255,255,0.5)'}}>
      {text}
    </div>
  ) : null;

// A picture that slowly pushes in and drifts, the way news explainers move over stills.
const KenBurns: React.FC<{image: string; frames: number; seed: number; dim?: number}> = ({image, frames, seed, dim = 0}) => {
  const frame = useCurrentFrame();
  const p = interpolate(frame, [0, frames], [0, 1], clamp);
  const zoomIn = seed % 2 === 0;
  const scale = zoomIn ? 1.06 + 0.12 * p : 1.18 - 0.12 * p;
  const dx = (seed % 3 === 0 ? -1 : 1) * 30 * (p - 0.5);
  return (
    <AbsoluteFill style={{overflow: 'hidden'}}>
      <Img
        src={staticFile(image)}
        style={{width: '100%', height: '100%', objectFit: 'cover', transform: `scale(${scale}) translateX(${dx}px)`}}
      />
      <AbsoluteFill style={{background: `rgba(5,7,15,${dim})`}} />
    </AbsoluteFill>
  );
};

// ---------- scene types ----------

type P = {scene: Scene};

const Hook: React.FC<P> = ({scene}) => {
  const frame = useCurrentFrame();
  const s = spring({frame: frame - 4, fps: FPS, config: {damping: 12}});
  const text = scene.headline || scene.text || '';
  return (
    <>
      {scene.image ? <KenBurns image={scene.image} frames={scene.frames} seed={scene.id} dim={0.45} /> : null}
      <AbsoluteFill style={{background: 'linear-gradient(180deg, rgba(5,7,15,0) 30%, rgba(5,7,15,0.85) 75%)'}} />
      <AbsoluteFill style={{justifyContent: 'center', alignItems: 'center', padding: '0 70px 300px'}}>
        <div
          style={{
            // Up to two lines: the hook question should dominate the first frame.
            fontSize: fit(text, 128, 1700), fontWeight: 900, color: 'white', textAlign: 'center', lineHeight: 1.18,
            textWrap: 'balance', textShadow: '0 6px 30px rgba(0,0,0,0.8)',
            transform: `scale(${0.85 + 0.15 * s})`, opacity: s,
          }}
        >
          {text}
        </div>
        <div style={{marginTop: 40, width: 220 * s, height: 12, borderRadius: 6, background: ACCENT}} />
      </AbsoluteFill>
    </>
  );
};

const Illustration: React.FC<P> = ({scene}) => {
  const frame = useCurrentFrame();
  const s = spring({frame: frame - 3, fps: FPS, config: {damping: 15}});
  return (
    <>
      {scene.image ? <KenBurns image={scene.image} frames={scene.frames} seed={scene.id} /> : null}
      <AbsoluteFill style={{background: 'linear-gradient(180deg, rgba(5,7,15,0.75) 0%, rgba(5,7,15,0) 28%, rgba(5,7,15,0) 60%, rgba(5,7,15,0.75) 100%)'}} />
      {scene.credit ? (
        <div style={{position: 'absolute', top: 40, right: 40, maxWidth: 640, textAlign: 'right', fontSize: 22, color: 'rgba(255,255,255,0.8)', textShadow: '0 1px 6px rgba(0,0,0,0.9)'}}>
          {scene.credit}
        </div>
      ) : null}
      {scene.headline ? (
        <div style={{position: 'absolute', top: 170, width: '100%', display: 'flex', justifyContent: 'center'}}>
          <div
            style={{
              fontSize: fit(scene.headline, 84, 860), fontWeight: 900, color: '#0b1020', background: ACCENT,
              padding: '14px 40px', borderRadius: 18, transform: `translateY(${(1 - s) * -80}px)`, opacity: s,
              boxShadow: '0 10px 40px rgba(0,0,0,0.45)',
            }}
          >
            {scene.icon ? `${scene.icon} ` : ''}
            {scene.headline}
          </div>
        </div>
      ) : null}
    </>
  );
};

const NumberScene: React.FC<P> = ({scene}) => {
  const frame = useCurrentFrame();
  const d = scene.data || {};
  const p = interpolate(frame, [0, scene.frames * 0.7], [0, 1], {...clamp, easing: Easing.out(Easing.cubic)});
  const pop = spring({frame, fps: FPS, config: {damping: 12}});
  const target = Number(d.count_to ?? 0);
  const decimals = Number(d.decimals ?? (Number.isInteger(target) ? 0 : 1));
  const shown = (target * p).toLocaleString('en-US', {minimumFractionDigits: decimals, maximumFractionDigits: decimals});
  const text = `${d.prefix ?? ''}${shown}${d.suffix ?? ''}`;
  return (
    <Center>
      {scene.icon ? <div style={{fontSize: 150, opacity: 0.9, marginBottom: 10}}>{scene.icon}</div> : null}
      {d.label ? <div style={{fontSize: fit(d.label, 60), color: MUTED, marginBottom: 10, textAlign: 'center'}}>{d.label}</div> : null}
      <div
        style={{
          fontSize: fit(text, 220, 960), fontWeight: 900, color: toneColor(d.tone), fontVariantNumeric: 'tabular-nums',
          transform: `scale(${0.6 + 0.4 * pop})`,
        }}
      >
        {text}
      </div>
      {d.note ? <div style={{fontSize: 52, color: 'white', marginTop: 10, textAlign: 'center'}}>{d.note}</div> : null}
      <Source text={scene.source} />
    </Center>
  );
};

const Percent: React.FC<P> = ({scene}) => {
  const frame = useCurrentFrame();
  const d = scene.data || {};
  const r = 170;
  const C = 2 * Math.PI * r;
  const share = Math.min(1, Math.max(0, Number(d.value ?? 50) / 100));
  const p = interpolate(frame, [0, scene.frames * 0.7], [0, share], {...clamp, easing: Easing.out(Easing.cubic)});
  const display = d.display || `${Math.round(Number(d.value ?? 0))}%`;
  return (
    <Center>
      <Headline text={scene.headline} />
      <div style={{position: 'relative', width: 460, height: 460}}>
        <svg width={460} height={460} viewBox="0 0 460 460">
          <circle cx={230} cy={230} r={r} fill="none" stroke="rgba(255,255,255,0.12)" strokeWidth={56} />
          <circle
            cx={230} cy={230} r={r} fill="none" stroke={toneColor(d.tone)} strokeWidth={56}
            strokeDasharray={`${C * p} ${C}`} transform="rotate(-90 230 230)"
          />
        </svg>
        <div style={{position: 'absolute', inset: 0, display: 'flex', flexDirection: 'column', justifyContent: 'center', alignItems: 'center'}}>
          <div style={{fontSize: fit(display, 96, 300), fontWeight: 900, color: toneColor(d.tone)}}>{display}</div>
          {d.label ? <div style={{fontSize: 40, color: MUTED, maxWidth: 300, textAlign: 'center'}}>{d.label}</div> : null}
        </div>
      </div>
      <Source text={scene.source} />
    </Center>
  );
};

const Bars: React.FC<P> = ({scene}) => {
  const frame = useCurrentFrame();
  const items: {label: string; value: number; display?: string}[] = (scene.data?.items || []).slice(0, 5);
  const max = Math.max(1e-9, ...items.map((i) => Math.abs(Number(i.value))));
  const barW = items.length > 3 ? 130 : 170;
  return (
    <Center>
      <Headline text={scene.headline} />
      <div style={{display: 'flex', alignItems: 'flex-end', gap: items.length > 3 ? 40 : 70, height: 720}}>
        {items.map((item, i) => {
          const s = spring({frame: frame - i * 5, fps: FPS, config: {damping: 15}});
          const color = PALETTE[i % PALETTE.length];
          return (
            <div key={i} style={{display: 'flex', flexDirection: 'column', alignItems: 'center'}}>
              <div style={{fontSize: fit(item.display, 58, 240), fontWeight: 900, color, opacity: s, marginBottom: 14}}>
                {item.display ?? item.value}
              </div>
              <div
                style={{
                  width: barW, height: (Math.abs(Number(item.value)) / max) * 500 * s, background: color,
                  borderRadius: '16px 16px 0 0', boxShadow: `0 0 40px ${color}55`,
                }}
              />
              <div style={{fontSize: fit(item.label, 48, 220), color: 'white', marginTop: 18, maxWidth: barW + 60, textAlign: 'center'}}>
                {item.label}
              </div>
            </div>
          );
        })}
      </div>
      <Source text={scene.source} />
    </Center>
  );
};

const Compare: React.FC<P> = ({scene}) => {
  const frame = useCurrentFrame();
  const d = scene.data || {};
  const sides = [d.left || {}, d.right || {}];
  const vs = spring({frame: frame - 10, fps: FPS, config: {damping: 9}});
  return (
    <Center>
      <Headline text={scene.headline} />
      <div style={{display: 'flex', alignItems: 'stretch', gap: 30, position: 'relative'}}>
        {sides.map((side: any, i: number) => {
          const s = spring({frame: frame - i * 6, fps: FPS, config: {damping: 14}});
          const color = i === 0 ? BLUE : ACCENT;
          return (
            <div
              key={i}
              style={{
                width: 420, padding: '40px 24px', borderRadius: 28, background: 'rgba(255,255,255,0.06)',
                border: `4px solid ${color}`, textAlign: 'center', opacity: s,
                transform: `translateX(${(1 - s) * (i === 0 ? -120 : 120)}px)`,
              }}
            >
              {side.icon ? <div style={{fontSize: 110}}>{side.icon}</div> : null}
              <div style={{fontSize: fit(side.label, 60, 380), fontWeight: 800, color, margin: '10px 0'}}>{side.label}</div>
              {side.value ? (
                // Two balanced lines at most: long phrases stay large instead of shrinking to fit one line.
                <div style={{fontSize: fit(side.value, 84, 740), fontWeight: 900, color: 'white', lineHeight: 1.2, textWrap: 'balance'}}>
                  {side.value}
                </div>
              ) : null}
              {side.note ? <div style={{fontSize: 40, color: MUTED, marginTop: 10, textWrap: 'balance'}}>{side.note}</div> : null}
            </div>
          );
        })}
        <div
          style={{
            position: 'absolute', left: '50%', top: '50%', transform: `translate(-50%, -50%) scale(${vs})`,
            width: 120, height: 120, borderRadius: 60, background: RED, color: 'white', fontSize: 52, fontWeight: 900,
            display: 'flex', justifyContent: 'center', alignItems: 'center', boxShadow: '0 0 40px rgba(0,0,0,0.6)',
          }}
        >
          VS
        </div>
      </div>
      <Source text={scene.source} />
    </Center>
  );
};

const List: React.FC<P> = ({scene}) => {
  const frame = useCurrentFrame();
  const items: string[] = (scene.data?.items || []).slice(0, 5);
  const marker = scene.data?.marker || '✓';
  return (
    <Center>
      {scene.icon ? <div style={{fontSize: 140, marginBottom: 10}}>{scene.icon}</div> : null}
      <Headline text={scene.headline} />
      <div style={{display: 'flex', flexDirection: 'column', alignItems: 'flex-start'}}>
        {items.map((text, i) => {
          const s = spring({frame: frame - 8 - i * 7, fps: FPS, config: {damping: 14}});
          return (
            <div
              key={i}
              style={{
                fontSize: fit(text, 76, 820), fontWeight: 800, color: 'white', margin: '14px 0', opacity: s,
                transform: `translateX(${(1 - s) * -120}px)`,
              }}
            >
              <span style={{color: marker === '✗' ? RED : GREEN, marginRight: 26}}>{marker}</span>
              {text}
            </div>
          );
        })}
      </div>
    </Center>
  );
};

const Statement: React.FC<P> = ({scene}) => {
  const frame = useCurrentFrame();
  const text = scene.text || scene.headline || '';
  const highlight: string = scene.data?.highlight || '';
  const chars = Array.from(text);
  const start = highlight ? text.indexOf(highlight) : -1;
  const hiStart = start >= 0 ? Array.from(text.slice(0, start)).length : -1;
  const hiEnd = hiStart >= 0 ? hiStart + Array.from(highlight).length : -1;
  const size = fit(text, 130, 900);
  return (
    <Center>
      {scene.icon ? <div style={{fontSize: 150, marginBottom: 30}}>{scene.icon}</div> : null}
      <div style={{fontSize: size, fontWeight: 900, textAlign: 'center', lineHeight: 1.25, textWrap: 'balance'}}>
        {chars.map((ch, i) => {
          const s = spring({frame: frame - i * 1.6, fps: FPS, config: {damping: 16}});
          const hi = i >= hiStart && i < hiEnd;
          return (
            <span key={i} style={{display: 'inline-block', color: hi ? ACCENT : 'white', opacity: s, transform: `translateY(${(1 - s) * 30}px)`}}>
              {ch}
            </span>
          );
        })}
      </div>
    </Center>
  );
};

const IconScene: React.FC<P> = ({scene}) => {
  const frame = useCurrentFrame();
  const s = spring({frame, fps: FPS, config: {damping: 8}});
  const float = Math.sin(frame / 8) * 10;
  return (
    <Center>
      <div style={{fontSize: 300, transform: `scale(${s}) translateY(${float}px)`, marginBottom: 30}}>{scene.icon || '💡'}</div>
      <Headline text={scene.headline} />
      {scene.text ? <div style={{fontSize: fit(scene.text, 60), color: MUTED, textAlign: 'center', marginTop: -20}}>{scene.text}</div> : null}
    </Center>
  );
};

const MapPin: React.FC<P> = ({scene}) => {
  const frame = useCurrentFrame();
  const d = scene.data || {};
  const drop = spring({frame, fps: FPS, config: {damping: 10}});
  const ring = interpolate(frame % 40, [0, 40], [0, 1]);
  return (
    <Center>
      <Headline text={scene.headline} />
      <div style={{position: 'relative', width: 300, height: 300, display: 'flex', justifyContent: 'center', alignItems: 'flex-end'}}>
        <div
          style={{
            position: 'absolute', bottom: -10, width: 200 * (0.4 + ring), height: 60 * (0.4 + ring), borderRadius: '50%',
            border: `4px solid ${RED}`, opacity: 1 - ring,
          }}
        />
        <svg viewBox="0 0 60 80" width={180} height={240} style={{transform: `translateY(${(1 - drop) * -420}px)`}}>
          <path d="M30,78 C30,78 4,46 4,28 A26,26 0 0 1 56,28 C56,46 30,78 30,78 Z" fill={RED} />
          <circle cx={30} cy={28} r={10} fill="white" />
        </svg>
      </div>
      <div style={{fontSize: fit(d.place, 90), fontWeight: 900, color: 'white', marginTop: 40}}>{d.place}</div>
      {d.label ? <div style={{fontSize: fit(d.label, 56), color: MUTED, marginTop: 10, textAlign: 'center'}}>{d.label}</div> : null}
      {d.value ? <div style={{fontSize: fit(d.value, 130), fontWeight: 900, color: ACCENT, marginTop: 10}}>{d.value}</div> : null}
      <Source text={scene.source} />
    </Center>
  );
};

const Ending: React.FC<P> = ({scene}) => {
  const frame = useCurrentFrame();
  const s = spring({frame, fps: FPS, config: {damping: 12}});
  const pulse = 1 + 0.05 * Math.sin(frame / 5);
  return (
    <>
      {scene.image ? <KenBurns image={scene.image} frames={scene.frames} seed={scene.id} dim={0.7} /> : null}
      <Center>
        <div style={{fontSize: 150, fontWeight: 900, color: 'white', transform: `scale(${s})`}}>{scene.data?.title || '关注我'}</div>
        <div style={{fontSize: 62, color: MUTED, margin: '30px 0 70px'}}>{scene.data?.tagline || '带你了解更多世界真相'}</div>
        <div
          style={{
            fontSize: 64, fontWeight: 800, color: '#0b1020', background: ACCENT, borderRadius: 60,
            padding: '22px 80px', transform: `scale(${pulse * s})`, boxShadow: `0 0 50px ${ACCENT}66`,
          }}
        >
          {scene.data?.button || '+ 关注'}
        </div>
      </Center>
    </>
  );
};

// The paper itself, full screen: its first page fills the frame (a blurred copy fills what a
// PDF page leaves uncovered — no dark edges). mode "hook": the opening question over the page;
// mode "source": the camera moves in on the title while journal, date and Chinese title show.
const Paper: React.FC<P> = ({scene}) => {
  const frame = useCurrentFrame();
  const d = scene.data || {};
  const hook = d.mode === 'hook';
  const s = spring({frame: frame - 3, fps: FPS, config: {damping: 14}});
  const p = interpolate(frame, [0, scene.frames], [0, 1], clamp);
  // the page's text is set large with narrow margins (journal_video.PAGE_MARGIN): push in gently so it stays in frame
  const scale = hook ? 1 + 0.06 * p : 1.06 + 0.08 * p;
  const y = hook ? -30 * p : -40 - 60 * p;
  return (
    <>
      {scene.image ? (
        <AbsoluteFill style={{overflow: 'hidden', background: 'white'}}>
          <Img
            src={staticFile(scene.image)}
            style={{position: 'absolute', width: '100%', height: '100%', objectFit: 'cover', filter: 'blur(30px) brightness(0.85)', transform: 'scale(1.2)'}}
          />
          <Img
            src={staticFile(scene.image)}
            style={{position: 'absolute', top: 0, left: 0, width: '100%', transformOrigin: '50% 12%', transform: `translateY(${y}px) scale(${scale})`}}
          />
        </AbsoluteFill>
      ) : null}
      <AbsoluteFill
        style={{
          background: hook
            ? 'linear-gradient(180deg, rgba(5,7,15,0.92) 0%, rgba(5,7,15,0.75) 9%, rgba(5,7,15,0.05) 17%, rgba(5,7,15,0.2) 28%, rgba(5,7,15,0.88) 46%, rgba(5,7,15,0.94) 100%)'
            : 'linear-gradient(180deg, rgba(5,7,15,0.92) 0%, rgba(5,7,15,0.75) 9%, rgba(5,7,15,0) 19%, rgba(5,7,15,0) 55%, rgba(5,7,15,0.85) 76%)',
        }}
      />
      <div style={{position: 'absolute', top: 70, width: '100%', display: 'flex', flexDirection: 'column', alignItems: 'center', opacity: s}}>
        <div
          style={{
            fontSize: fit(d.journal, 60, 900), fontWeight: 900, color: '#0b1020', background: ACCENT, padding: '8px 28px',
            borderRadius: 12, textAlign: 'center', maxWidth: 960, boxShadow: '0 8px 30px rgba(0,0,0,0.4)',
          }}
        >
          {d.journal}
        </div>
        {/* the page itself shows the English name right below; the date is enough here */}
        <div style={{marginTop: 10, fontSize: 32, fontWeight: 700, color: 'white', background: 'rgba(5,7,15,0.6)', padding: '4px 18px', borderRadius: 10}}>
          {d.date}
        </div>
      </div>
      {hook ? (
        <div style={{position: 'absolute', top: 980, left: 70, right: 70, display: 'flex', flexDirection: 'column', alignItems: 'center'}}>
          <div
            style={{
              fontSize: fit(scene.headline, 118, 1650), fontWeight: 900, color: 'white', textAlign: 'center', lineHeight: 1.18,
              textWrap: 'balance', textShadow: '0 6px 30px rgba(0,0,0,0.9)', transform: `scale(${0.85 + 0.15 * s})`, opacity: s,
            }}
          >
            {scene.headline}
          </div>
          <div style={{marginTop: 36, width: 220 * s, height: 12, borderRadius: 6, background: ACCENT}} />
        </div>
      ) : scene.headline ? (
        <div style={{position: 'absolute', top: 1270, width: '100%', display: 'flex', justifyContent: 'center'}}>
          <div
            style={{
              fontSize: fit(scene.headline, 66, 880), fontWeight: 900, color: '#0b1020', background: ACCENT, padding: '12px 36px',
              borderRadius: 16, opacity: s, transform: `translateY(${(1 - s) * 60}px)`, boxShadow: '0 10px 40px rgba(0,0,0,0.45)',
            }}
          >
            {scene.headline}
          </div>
        </div>
      ) : null}
      {d.label ? (
        <div style={{position: 'absolute', top: hook ? 1410 : 1380, width: '100%', display: 'flex', justifyContent: 'center'}}>
          <div style={{fontSize: 26, color: 'rgba(255,255,255,0.85)', background: 'rgba(5,7,15,0.6)', padding: '4px 16px', borderRadius: 8}}>
            {d.label}
          </div>
        </div>
      ) : null}
    </>
  );
};

const SCENES: Record<string, React.FC<P>> = {
  paper: Paper,
  hook: Hook,
  illustration: Illustration,
  number: NumberScene,
  percent: Percent,
  bars: Bars,
  compare: Compare,
  list: List,
  statement: Statement,
  icon: IconScene,
  map: MapPin,
  ending: Ending,
};

// Background music ducks under the voice: 60% of its level while words are spoken,
// 140% in pauses, eased over ~0.5 s so it breathes instead of pumping.
const duckedVolume = (captions: Caption[], level: number) => (frame: number) => {
  const t = frame / FPS;
  let speaking = 0;
  for (let k = -3; k <= 3; k++) {
    const u = t + k * 0.08;
    if (captions.some((c) => u >= c.start - 0.1 && u < c.end + 0.1)) speaking++;
  }
  const w = speaking / 7;
  return level * (1.4 - 0.8 * w);
};

export const Explainer: React.FC<ExplainerProps> = ({scenes, captions, voice, bgm, bgmVolume, sfx, durationInFrames}) => (
  <AbsoluteFill style={{background: '#05070f'}}>
    <Background />
    {scenes.map((scene) => {
      const Comp = SCENES[scene.type] || Statement;
      return (
        <Sequence key={scene.id} from={scene.from} durationInFrames={scene.frames}>
          <SceneShell frames={scene.frames}>
            <Comp scene={scene} />
          </SceneShell>
        </Sequence>
      );
    })}
    <Progress total={durationInFrames} />
    <Captions captions={captions} />
    <Audio src={staticFile(voice)} />
    {bgm ? <Audio src={staticFile(bgm)} volume={duckedVolume(captions, bgmVolume ?? 0.1)} /> : null}
    {(sfx || []).map((effect, i) => (
      <Sequence key={`sfx-${i}`} from={effect.from} durationInFrames={FPS * 2}>
        <Audio src={staticFile(effect.file)} volume={effect.volume} />
      </Sequence>
    ))}
  </AbsoluteFill>
);
