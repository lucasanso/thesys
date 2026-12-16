import { maxLibraryPdfs } from './client'

export function Tutorial() {
  return <>
    <div className="page-heading"><div><h1>Tutorial</h1><p>Prepare as fontes e revise uma tese no Thesys.</p></div></div>
    <section className="panel tutorial">
      <h2>Da biblioteca à análise</h2>
      <ol>
        <li><strong>Crie um projeto.</strong> Use um projeto por pesquisa para organizar a tese e as fontes.</li>
        <li><strong>Adicione os artigos em Biblioteca.</strong> Importe até {maxLibraryPdfs} PDFs por lote e aguarde o estado Disponível. O Thesys indexa trechos dos artigos para recuperá-los durante a análise. Confira os metadados de autor, ano e DOI.</li>
        <li><strong>Envie o material.</strong> Em Análise profunda, entregue um PDF, DOCX ou texto colado. O Thesys localiza artigos pertinentes na biblioteca. Para usar o modelo, autorize o envio de trechos em Configurações.</li>
        <li><strong>Confira o relatório em Auditorias.</strong> Filtre o histórico por tipo de material e idioma. Revise a classificação, a justificativa e a confiança de cada afirmação. Abra a evidência, registre a revisão e exporte em CSV ou JSON.</li>
      </ol>
    </section>
    <section className="panel tutorial">
      <h2>O que cada ferramenta verifica</h2>
      <dl>
        <dt>Chat</dt><dd>Faça perguntas, peça sugestões, revise ou rascunhe textos. Para perguntas sobre artigos, abra as citações e os documentos encontrados. Passe o mouse sobre Fontes para anexar PDF, DOCX ou texto ao chat.</dd>
        <dt>Recursos do chat</dt><dd>Use Buscar trechos ou Listar referências para consultar as fontes sem chamar o modelo. Com o uso do modelo autorizado, use Sintetizar evidências ou Comparar fontes para responder a uma pergunta com citações.</dd>
        <dt>Análise profunda</dt><dd>Percorre o texto extraído e procura evidências na biblioteca do projeto. Prioriza a referência citada quando localizada. O relatório vincula as classificações aos artigos e às páginas usadas na análise.</dd>
        <dt>Seções da tese</dt><dd>Abra um PDF no mapa, distribua as páginas em seções e analise uma delas por vez. O histórico permite restringir as teses a uma seção. As sugestões de estrutura seguem as <a className="text-button" href="https://doi.org/10.11606/9786598386221">diretrizes da USP</a>.</dd>
        <dt>Português e inglês</dt><dd>A busca vetorial multilíngue recupera trechos por significado, mesmo quando o material e o artigo estão em idiomas diferentes. A citação permanece no idioma original.</dd>
        <dt>Confiança estimada</dt><dd>O índice de 0 a 100 leva em conta a evidência literal, a identificação da referência, a confirmação em segunda leitura quando disponível e as pendências. Ele orienta a revisão e ainda carece de calibração com teses reais.</dd>
        <dt>Risco de plágio</dt><dd>Sinaliza trechos coincidentes sem crédito. Citações diretas com crédito e expressões correntes aparecem como coincidências literais. A coincidência textual é um indício que exige avaliação humana.</dd>
        <dt>Análise de estilo</dt><dd>No relatório, examine os sinais de escrita em trechos com pelo menos 120 palavras e cinco frases. A estimativa percentual depende de um corpus calibrado e comparável.</dd>
        <dt>Revisão de fontes e versões</dt><dd>Use a consulta DOI no Crossref para conferir metadados bibliográficos. Em Comparar versões, veja parágrafos incluídos, excluídos, movidos e alterados. A aderência ao referencial teórico completo exige revisão do pesquisador.</dd>
      </dl>
    </section>
  </>
}
