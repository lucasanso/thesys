export function Tutorial() {
  return <>
    <div className="page-heading"><div><h1>Tutorial</h1><p>Prepare as fontes e revise uma tese no Thesys.</p></div></div>
    <section className="panel tutorial">
      <h2>Da biblioteca à análise</h2>
      <ol>
        <li><strong>Crie um projeto.</strong> Use um projeto por pesquisa para organizar a tese e as fontes.</li>
        <li><strong>Adicione os artigos em Biblioteca.</strong> Importe até 100 PDFs por lote e aguarde o estado Disponível. O Thesys indexa trechos dos artigos para recuperá-los durante a análise. Confira os metadados de autor, ano e DOI.</li>
        <li><strong>Adicione a tese ou cole um trecho.</strong> Em Auditorias, selecione as páginas e revise a prévia. Se a bibliografia estiver fora do trecho, cole-a em Mais opções de escopo. Para usar o modelo, autorize o envio de trechos em Configurações.</li>
        <li><strong>Confira o relatório.</strong> Revise classificação, justificativa e confiança de cada afirmação. Abra a página da evidência, registre sua revisão e exporte em CSV ou JSON.</li>
      </ol>
    </section>
    <section className="panel tutorial">
      <h2>O que cada ferramenta verifica</h2>
      <dl>
        <dt>Modo Perguntar</dt><dd>Converse sobre os artigos, tire dúvidas e abra os documentos que o chat encontrar. Passe o mouse sobre Fontes ou acione o botão por toque ou teclado. PDFs e DOCX ficam na conversa. Um texto colado serve de fonte para a próxima mensagem. Novo chat arquiva a conversa e suas evidências por 30 dias.</dd>
        <dt>Modo Análise</dt><dd>Escolha ou envie o material a analisar e as fontes de comparação. Aceita PDF, DOCX e texto colado. O Thesys cruza todo o texto extraído em blocos e registra a cobertura, a classificação, a justificativa e a confiança estimada em um relatório.</dd>
        <dt>Auditoria factual</dt><dd>Compara cada afirmação com a referência indicada e pode apontar sustentação, apoio parcial, contradição ou falta de sustentação. Uma referência ausente ou evidência inconclusiva gera indeterminada.</dd>
        <dt>Confiança estimada</dt><dd>O índice de 0 a 100 leva em conta a evidência literal, a identificação da referência, a confirmação em segunda leitura quando disponível e as pendências. Ele orienta a revisão e ainda carece de calibração com teses reais.</dd>
        <dt>Risco de plágio</dt><dd>Mostra coincidências de pelo menos 15 palavras consecutivas com artigos indexados no projeto. Trechos entre aspas recebem uma indicação própria. Confira o crédito e o contexto no original.</dd>
        <dt>Análise de estilo</dt><dd>Em Ferramentas, examine sinais estilísticos em textos com pelo menos 120 palavras e cinco frases. A estimativa percentual depende de corpus calibrado e a autoria exige avaliação humana.</dd>
        <dt>Revisão de fontes e versões</dt><dd>Use a consulta DOI no Crossref para conferir metadados bibliográficos. Em Comparar versões, veja parágrafos incluídos, excluídos, movidos e alterados. A aderência ao referencial teórico completo exige revisão do pesquisador.</dd>
      </dl>
    </section>
  </>
}
