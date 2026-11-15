import React from 'react';
import {Composition} from 'remotion';
import {Explainer, ExplainerProps} from './Explainer';

const placeholder: ExplainerProps = {
  fps: 30,
  durationInFrames: 90,
  scenes: [{id: 1, type: 'statement', from: 0, frames: 90, text: '没有输入数据'}],
  captions: [],
  voice: 'voice.mp3',
};

export const Root: React.FC = () => (
  <Composition
    id="Explainer"
    component={Explainer}
    width={1080}
    height={1920}
    fps={30}
    durationInFrames={90}
    defaultProps={placeholder}
    calculateMetadata={({props}) => ({durationInFrames: props.durationInFrames, fps: props.fps})}
  />
);
