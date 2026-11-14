# Painel e vídeo original — 0.18.12

A opção de sincronização UTC da 0.18.11 foi preservada.

## Escopo

- Removidos os quatro painéis inferiores e seus renderizadores: resumo detalhado, alertas, armazenamento/gravação e configurações brutas.
- Informações essenciais agora ficam acima das lentes e do PTZ.
- Retiradas as consultas de inicialização `getPlatformID`, `getNetWorkState` e `getAPLanP2PSupport`. Credenciais RTSP passaram a ser obtidas somente sob demanda de mídia.
- `get_deviceFeatures` permanece para identificação, canais e bloqueio de firmware da escrita UTC; o status devolve somente os quatro campos essenciais dessa leitura.

## Câmera real

Os dois substreams `ch00_1` e `ch01_1` foram abertos sequencialmente por seis segundos com o comando final do App. Ambos forneceram H.264 High, 640×360, codec MP4 `avc1.640016`. Os fragmentos gerados foram decodificados com sucesso pelo FFmpeg, sem salvar imagens ou vídeos no repositório.

O comando usa `-c:v copy`. Não há encoder, filtro de escala, filtro de FPS ou ajuste de qualidade. `+genpts` gera timestamps necessários ao contêiner MP4; não recodifica a imagem. A cadência é a do fluxo recebido, sujeita aos timestamps da câmera; não foi imposta uma taxa de cinco FPS. O anúncio RTSP original informa 15 FPS e o FFmpeg pode estimar outra cadência ao medir timestamps.

Há uma sessão por vez no App. Capturas adicionais são suspensas durante vídeo, sem manter o bloqueio usado pelo PTZ. Não foram enviados comandos de movimento nem alterações de qualidade da câmera nesses testes.

## Testes locais

Os testes Python cobrem o comando de cópia, allowlist dos substreams, autenticação antes de mídia, sessão única, limpeza do processo, liberação dos bloqueios, ausência de captura RTSP paralela e remoção das consultas exclusivas dos painéis retirados. A suíte de UTC e os testes PTZ existentes continuam presentes.

As funções backend de movimento, inferência de canal e ordenação PTZ e os handlers JavaScript originais de movimento/parada foram comparados com a cópia anterior à alteração; permaneceram idênticos.

O painel foi exercitado no Edge com um padrão H.264 sintético, sem imagens privadas. Foram verificadas reprodução nas duas lentes, controles PTZ habilitados durante vídeo, informações no topo, ausência dos painéis removidos e layout móvel sem rolagem horizontal.

Resultado: **82 testes Python aprovados**. No navegador, foram decodificados 499 frames em aproximadamente 33 segundos; o buffer antigo foi descartado e não houve erros de JavaScript. O perfil real `avc1.640016` foi aceito pelo MediaSource do navegador.

## Limites

Não foi instalado no Supervisor/Home Assistant nem compilado o container Linux nesta máquina. O teste de navegador usa vídeo sintético; os testes reais dos substreams foram feitos separadamente. O comportamento sob carga prolongada, com NVR concorrente e em outros navegadores ainda exige validação. A versão não foi publicada no GitHub nesta etapa.

Vídeo é opcional, sem áudio e requer MediaSource/H.264. Compatibilidade com H.265 e múltiplos vídeos simultâneos não foram adicionados. Capturas por frame permanecem disponíveis quando o vídeo não estiver ativo.
