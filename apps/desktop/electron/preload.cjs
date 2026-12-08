// Ponte entre a tela e o processo principal. Expõe só quatro funções, nada do Node.
const { contextBridge, ipcRenderer } = require('electron');

contextBridge.exposeInMainWorld('atende', {
  plataforma: process.platform,
  chamar: (metodo, argumento) => ipcRenderer.invoke('atende:chamar', metodo, argumento),
  enderecos: () => ipcRenderer.invoke('atende:enderecos'),
  salvarEnderecos: (novos) => ipcRenderer.invoke('atende:salvar-enderecos', novos),
  // Só os dois ids: o processo principal baixa, pergunta onde salvar e grava.
  salvarArquivo: (conversa, arquivo) => ipcRenderer.invoke('atende:salvar-arquivo', conversa, arquivo),
});
