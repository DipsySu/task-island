import { useEffect, useRef, useState } from 'react';

const asset = name => '/assets/' + name;
const defaults = { dock: 'notch', display: 'laptop', sound: true, lifeSize: false };

function readPreferences() {
  try {
    return { ...defaults, ...JSON.parse(localStorage.getItem('notch-preview:preferences') || '{}') };
  } catch {
    return defaults;
  }
}

function Choices({ title, value, options, onChange }) {
  return <fieldset><legend>{title}</legend><div className="choices">
    {options.map(([key, label]) => <label key={key}>
      <input type="radio" checked={value === key} name={title} onChange={() => onChange(key)}/>
      <span>{label}</span>
    </label>)}
  </div></fieldset>;
}

export function App() {
  const [prefs, setPrefs] = useState(readPreferences);
  const [view, setView] = useState('compact');
  const [answer, setAnswer] = useState(null);
  const [settings, setSettings] = useState(false);
  const [audioTip, setAudioTip] = useState('');
  const player = useRef(null);
  const timer = useRef(null);
  const header = useRef(null);
  const settingsButton = useRef(null);
  const settingsBox = useRef(null);
  const notch = prefs.dock === 'notch' && prefs.display === 'laptop';
  const pending = answer === null;
  const compact = view === 'compact';

  useEffect(() => {
    try { localStorage.setItem('notch-preview:preferences', JSON.stringify(prefs)); } catch {}
  }, [prefs]);
  useEffect(() => () => clearTimeout(timer.current), []);
  useEffect(() => {
    function outside(event) {
      if (settings && !settingsBox.current?.contains(event.target) &&
          !settingsButton.current?.contains(event.target)) setSettings(false);
    }
    function escape(event) {
      if (event.key !== 'Escape') return;
      clearTimeout(timer.current);
      if (settings) {
        setSettings(false);
        settingsButton.current?.focus();
      } else {
        setView('compact');
        header.current?.focus();
      }
    }
    document.addEventListener('pointerdown', outside);
    document.addEventListener('keydown', escape);
    return () => {
      document.removeEventListener('pointerdown', outside);
      document.removeEventListener('keydown', escape);
    };
  }, [settings]);

  const setPref = (key, value) => setPrefs(p => ({ ...p, [key]: value }));
  const changeView = value => {
    clearTimeout(timer.current);
    setView(value);
  };

  function playChime() {
    if (!player.current) player.current = new Audio(asset('attention-chime.wav'));
    player.current.currentTime = 0;
    player.current.play().then(() => setAudioTip('')).catch(() => setAudioTip('当前浏览器未能播放提示音'));
  }
  function simulate() {
    setSettings(false);
    setAnswer(null);
    changeView('request');
    if (prefs.sound) playChime();
    timer.current = setTimeout(() => setView('compact'), 6500);
  }
  function choose(environment) {
    setAnswer(environment);
    changeView('receipt');
    header.current?.focus();
    timer.current = setTimeout(() => setView('compact'), 4200);
  }
  function toggleHeader() {
    setSettings(false);
    changeView(compact ? (pending ? 'request' : 'sessions') : 'compact');
  }

  return <main className={'desktop' + (prefs.lifeSize ? ' actual' : '')}>
    <div className="wallpaper" aria-hidden="true"/>
    <div className="menu" aria-hidden="true">
      <div className="menu-name"><img src={asset('apple.png')} alt=""/><b>文本编辑</b></div>
      <img className="system-icons" src={asset('system.png')} alt=""/>
    </div>
    {prefs.display === 'laptop' && !notch && <div className="standalone-camera" aria-hidden="true"/>}
    <div className={'enclosure ' + (notch ? 'docked' : 'floating')}>
      <section className={'island ' + (compact ? 'closed' : 'open')} aria-label="AI 任务岛">
        <div className="toprow">
          <button ref={header} className="task-button" onClick={toggleHeader}
            aria-expanded={!compact} aria-label={compact ? '展开修登录任务' : '收起任务岛'}>
            <span className="task-name"><img src={asset('activity.png')} alt=""/>修登录</span>
            <span className="activity-text">正在跑测试</span>
          </button>
          <button className={'more ' + (pending && compact ? 'waiting' : '')}
            aria-label={pending && compact ? '1 项等你，查看请求' : '查看另外两个任务'}
            aria-expanded={view === 'sessions'} onClick={() => {
              setSettings(false);
              changeView(view === 'sessions' ? 'compact' : pending && compact ? 'request' : 'sessions');
            }}>{pending && compact ? <><img src={asset('question.png')} alt=""/>1</> : '+2'}</button>
        </div>
        {notch && <img className="hardware" src={asset('camera.png')} alt="" aria-hidden="true"/>}
        {!compact && <div className="detail">
          {view === 'request' && <div className="question-line">
            <img src={asset('question.png')} className="q-icon" alt="待回应"/>
            <div className="question-copy"><strong>支付重试</strong><p>在哪个环境运行测试？</p></div>
            <div className="answers">{['本地','预发布'].map(name => <button key={name}
              onClick={() => choose(name)}>{name}</button>)}</div>
          </div>}
          {view === 'receipt' && <div className="receipt"><strong>支付重试</strong><span>正在{answer}环境重试</span></div>}
          {view === 'sessions' && <div className="sessions">
            {pending ? <button onClick={() => changeView('request')}><strong>支付重试</strong><span className="amber">等你选择测试环境 ›</span></button>
              : <div><strong>支付重试</strong><span>正在{answer}环境重试</span></div>}
            <div><strong>更新文档</strong><span>已暂停</span></div>
          </div>}
        </div>}
      </section>
    </div>
    <div className="controls">
      {settings && <section className="preferences" id="prefs" ref={settingsBox} aria-label="显示设置">
        <h2>显示设置</h2>
        <Choices title="停靠位置" value={prefs.dock} onChange={v => setPref('dock',v)}
          options={ [['notch','贴合 Mac 刘海'],['float','顶部悬浮']] }/>
        <Choices title="模拟屏幕" value={prefs.display} onChange={v => setPref('display',v)}
          options={ [['laptop','有刘海'],['external','外接显示器']] }/>
        {prefs.display === 'external' && prefs.dock === 'notch' && <p className="hint">当前屏幕采用顶部悬浮。</p>}
        <label className="check"><input type="checkbox" checked={prefs.sound}
          onChange={e => setPref('sound',e.target.checked)}/>待处理时响一声</label>
        <label className="check"><input type="checkbox" checked={prefs.lifeSize}
          onChange={e => setPref('lifeSize',e.target.checked)}/>按原尺寸预览</label>
      </section>}
      <div className="toolbar">
        <button onClick={simulate}>模拟新请求</button>
        <button ref={settingsButton} aria-expanded={settings} aria-controls="prefs"
          onClick={() => setSettings(!settings)}>显示设置</button>
      </div>
      {audioTip && <span role="status" className="audio-tip">{audioTip}</span>}
    </div>
    <span className="sr" aria-live="polite">{pending ? '支付重试等你选择测试环境' : '支付重试正在' + answer + '环境重试'}</span>
  </main>;
}
