(()=>{
  const root=document.documentElement;
  const media=window.matchMedia('(prefers-color-scheme: dark)');
  const key='studio-theme-v1';
  const localWeb=location.hostname==='127.0.0.1'||location.hostname==='localhost';
  const valid=v=>['auto','light','dark'].includes(v);
  function read(){
    // 本地 Python 服务每次启动的端口可能不同。只记录主题名。
    if(localWeb)try{
      const token=document.cookie.split(/;\s*/).find(x=>x.startsWith(key+'='));
      if(token&&valid(token.slice(key.length+1)))return token.slice(key.length+1);
    }catch{}
    try{const saved=localStorage.getItem(key);if(valid(saved))return saved}catch{}
    return 'auto';
  }
  let preference=read();
  function render(){
    const dark=preference==='dark'||(preference==='auto'&&media.matches);
    root.dataset.theme=dark?'dark':'light';
    root.style.colorScheme=root.dataset.theme;
    root.dataset.appearance=preference;
    document.querySelectorAll('#studio-theme button').forEach(b=>{
      b.setAttribute('aria-pressed',String(b.dataset.mode===preference));
    });
  }
  render();
  document.addEventListener('DOMContentLoaded',()=>{
    document.querySelectorAll('#studio-theme button').forEach(b=>b.addEventListener('click',()=>{
      preference=b.dataset.mode;
      render();
      try{localStorage.setItem(key,preference)}catch{}
      if(localWeb)try{document.cookie=key+'='+preference+'; Path=/; Max-Age=31536000; SameSite=Strict'}catch{}
    }));
    render();
  },{once:true});
  if(media.addEventListener)media.addEventListener('change',render);
  else if(media.addListener)media.addListener(render);
  function sync(){preference=read();render()}
  window.addEventListener('storage',e=>{if(e.key===key)sync()});
  if(localWeb)window.addEventListener('focus',()=>{
    try{if(document.cookie.split(/;\s*/).some(v=>v.startsWith(key+'=')))sync()}catch{}
  });
})();
