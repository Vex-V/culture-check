# Culture Check

Culture Check estimates which age groups a video's cultural cues reach.

**Live app:** https://culture-check.vercel.app

Upload an ad and choose a target audience. Culture Check finds the brands, places,
clothes and settings in each shot, estimates who each one reaches across six age groups
and two genders, judges whole-video appeal, and suggests same-role replacements for the
cues that miss.

## What it shows

- **Who each cue reaches:** estimated demographic affinity (−1 to 1) for each cue, by age
  and gender, with a short explanation of why it skews that way.
- **Who each moment reaches:** the same affinities mapped shot by shot.
- **Appeal of the whole video:** a score from −1 to 1 for each of six age groups,
  judging both the cues (weighted by salience) and what cues alone can't capture, such as
  tone, humour, pacing, and story.
- **Replacements:** same-role alternatives for cues that miss, scored for the target
  audience.
- **A written brief:** what works, what misses, and concrete edits to make.
- **An analyst:** answers follow-up questions using tools to score new ideas, explore
  categories, re-score for other demographics, or find moments in the video.
- **Real-world results:** judged appeal next to the reach by age that Meta publishes
  for ads shown in the EU.

## How it works

1. **Read the video.** [vidra](vidra/VENDORED.md) cuts the video into shots of 2–8
   seconds, describes each shot and transcribes the sound.
2. **Find the cues.** A model merges the shots into a deduplicated list of cultural cues.
3. **Estimate cue audiences.** Two parallel model draws estimate each cue's relative
   over-/under-indexing (−1 to 1) across six age groups and two genders, averaged to
   reduce variance. With a city, an additional call estimates local relevance (0 to 1).
4. **Judge the video.** A model scores the whole video for all six age groups, giving
   more weight to talent, music, brands, tone and story than to background settings.
5. **Find replacements.** A model proposes same-role stand-ins for the lowest-scoring
   cues and keeps those that meaningfully beat the original.
6. **Answer questions.** The analyst has five tools:

   | Tool | What it does |
   |---|---|
   | `check_fit` | Estimates the demographic profile and fit of any named thing or style |
   | `explore` | Lists what the audience over-indexes on in a category |
   | `what_if` | Re-scores every cue for another audience |
   | `find_moment` | Searches the video's shots |
   | `cue_detail` | Returns everything held about one cue |

## Limits

- Songs are not recognised automatically. Type the soundtrack into the upload form.
- People are not identified from their faces. Type their names into the upload form.
- Scores are model-estimated cultural affinities, not panel survey measurements.
- Results vary slightly between runs, because each run reads the video afresh.
- Uploaded reports are not saved. A report is gone when you leave the page.

## Run it

Requires Python 3.11 or later and an OpenAI key (`gpt-6-luna` by default).

```bash
python -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -e .
cp .env.example .env             # add OPENAI_API_KEY
culturecheck                     # http://127.0.0.1:8000
```

To run one video from the command line:

```bash
python scripts/run.py VIDEO --age 25_to_29 --gender female --location Austin
```

A minute of video takes about a minute on a CPU.

## Deploy

The app runs as one container on Vercel. The example reports go into the image from
`deploy/seed`, which is not in this repository.

```bash
python scripts/bundle.py deploy/seed
vercel deploy --prod
```

Set `OPENAI_API_KEY` (and optionally `CC_VLM=gpt-6-luna`, `CC_LLM=gpt-6-luna`) in the
project's environment variables, and connect a private Blob store. Vercel refuses requests
over 4.5 MB, so large videos pass through the store and are deleted as soon as the app has
fetched them.

## Data

Uploads are deleted after each check. Uploaded frames and transcripts are sent to OpenAI.

## Licence

MIT, for this code and for the vendored copy of vidra ([vidra/LICENSE](vidra/LICENSE)).
