const fs = require("node:fs");
const path = require("node:path");

const synthesize = require(path.resolve(process.argv[2]));
const directory = path.resolve(process.argv[3]);
const lines = {
  en: ["Today we are testing automatic video editing.", "The second sentence comes after a long pause."],
  ru: ["Сегодня мы проверяем автоматический монтаж видео.", "После длинной паузы начинается второе предложение."]
};

async function main() {
  fs.mkdirSync(directory, {recursive: true});
  for (const [language, sentences] of Object.entries(lines)) {
    for (const [index, sentence] of sentences.entries()) {
      const wav = await synthesize(sentence, {voice: language, speed: 150});
      fs.writeFileSync(path.join(directory, language + index + ".wav"), wav);
    }
  }
}
main().catch(error => { console.error(error); process.exitCode = 1; });
