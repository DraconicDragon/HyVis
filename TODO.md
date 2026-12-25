# TODO

- display warning/note on model id change if source is not empty

- display better if tag got changed after filter in model tryout table
  - we can display tag filter changes in view tags catalog too

- IN model tryout flyout display how many files are present like in model details, or just show the whole table, make it reusable, might just work out?

- didnt look into it, but, theres currently usages of setText() to reset the button text, but wouldnt it be possible to have like a "resetText()" function for AppButton?

- media viewer in video page for previewing/trying out extraction
- make memory estimation logic in model tryout reusable, add to vibe, if not vibe, use in cli print/logs for hyvis

- Support applying model-recommended thresholds (`TagFilterRecommendation`) in Output Filter page & Model Tryout
  - Add a button/action on Output Filter page (Global & Model scope) to load/apply a model's recommended global + category thresholds from `vibe` (`session.tagger.recommendation` / `ModelDescriptor.get_consumer_setting(StandardConsumerSettingId.TAG_FILTER)`)
  - Re-add "Model Recommended" filter preview mode in `ModelTryoutWidget` once Output Filter supports it

- Config: Override TLT options for threshold overrides: true/checked by default?
  - UI: verify if TLT even supported for a model, show UI hint(s)

- [x] Config: update include/exclude tags description, especially in UI because is currently misleading as to what it does
  - [x] especially the "always-included/excluded" part since it still respects threshold
    - UI: add SemanticLabel about using add_tags instead if they want to have custom tag added
      - related: add tag validation if tag file is present?
        - do after model tryout since the whole download pipeline etc is inbegriffen here

- UI: API permission check
  - requires knowledge of what permissions are needed in the first place

- UI: when using custom HF repo for source, check download size should compare against original huggingface repo download size
  - only if possible through gated repo

- bump batch size default?
  - see if estimating usable batch size is viable

- setting for if max keyframes couldnt be reached (not enough keyframes), fill up to `max_keyframes` using uniform extraction

- option to discard "empty"/flat color frames, with threshold on whats acceptable?

- move video/anim threshold adjustment to output filter so it can be per model?
  - keep disabled as long as video / anim setting is disabled (default)
  - add math methods as option to tlt transform so its not only relative offset

- move add/remove tags to output filter?
  - also move model specific destination tag services there since it kinda doesnt fit to models page

- (vibe - ModelPlugin Metadata) Recommended thresholds for each model, in extra column in SUPPORTED_MODELS.md

- show at the end of processing summary another summary of why files were skipped, most often expected cause is likely no tags were emitted (eg all below threshold)
  - as example, this is possible if only rating tags are to be emitted from pixai-tagger-v1.0 and the recommended threshold is used, however the recommended threshold for rating category is an averaged out score of each rating tag, and in reality the recommended thresholds for each rating tag are WIDELY different (see best_threshold csv of animetimm tags) so for general, suggestive and questionable the ideal threshold is actually lower (i think)

- Consider: improve descriptiveness of config option's descriptions in config.py so they are more informative as tooltips in the GUI

- Something to do infer-only, but not send to push queue?
  - ~~DB currently does not save whether something has been successfully pushed and all~~
  - Would this even be useful?

## TODO For User Interface

- [ ] separate window for viewing logs in a table?
  - [ ] spawned from menu bar, will show latest to oldest
  - [ ] updates automatically like vscode (streaming content?)
  - [ ] displays info in a table with log level, time, module, line being columns?
  - [ ] options for filtering/sorting by log level, time etc

- Show extra validation error/warning (warning needs to be implemented, separate from errors) when:
  - E: Unkown tag service key is set in a combobox (eg when user loaded old config but the tag service doesnt exist anymore)
  - W: When a user inputted category is present but appears never in relation to any model ID; its an unkown category
    - Note on reasoning behind this: The metadata that presents which categories a model plugin/ID outputs is not a hard requirement, custom model files can also be used which may be finetunes and simply just work with existing code, but output undocumented categories

- Hash input widget below page queries or so, ie turning --extra-hash-file into a real config.py option
  - Actually, better would probably be to just open file dialog to the file and save path to file? I kinda don't want having to store a bunch of hashes in toml file (in theory the tag-related options can also fill up to a large amount, but not nearly as easily at least)
    - Or even less involved: we have cli arg options and such in launch dialog, then it's not tied to the UI and it's not expected to be saved
      - [ ] For now can just be a normal textbox, that is missing anyway (needs to have --no-preview locked there or something idk, or let user remove it and let them be on their own if they change any of that in the first place)

- Low priority: ~~Create~~ Use custom base/primitive widgets like AppButton and create more to replace base Qt ones, then use throughout UI to have better control over them
  - ~~Increase size of widgets by a bit so they are easier to hit~~ Only default dark mode fusion is really an "issue" (more like misleading design)
    - Change of UI layout to be in 2 columns (like add/remove tags) may be beneficial for efficient space usage
  - replace tables with custom compound of widgets, tables too much styling and extra functionality when i only kinda need rows of widgets together and table cells dont seem to be a nice place to put widgets into

- Least priority:
  - troubleshoot accent color application and dynamic updates at runtime
    - For custom themes that use QPalette, the QPalette needs to be reset to get updated accent color, so truly dynamic accent color not possible(?)
      - But at least it should be saved on launch so it can be used again, right now its not possible to use it after switching to custom theme

### Potential Settings To Implement

- Automatically open preview pages in Hydrus - if possible - on Launch in terminal popup spawn; or after terminal is launched (would remove the no preview cli arg)

## lower priority (in order, somewhat, maybe)

- Aesthetic scoring model support
  - with each passing moment i have less interest in this because available models are simply not good
    - the ones i know of seems to just use danbooru order:rank (hot) scoring over time and that is not good data when people upvote almost anything as long as vageen and booboo is to see in a "good enough" style with 1girl white background

- Stale bullet points regarding video/animation
  - [ ] (extraction) Do analysis and find frames with cuts or scene changes (too heavy likely)
  - [ ] UI for selecting/dropping video to see planning for that video

- better progress printing for preflight work (file metadata fetching)

- (need more info) magic byte fallback for metadata fetch incase hydrus mime type is "unknown" (suggesting its not set, which would be unexpected)

- (v2) support for deletion/removal of tags if confidence is below a certain threshold
  - can be useful if there's wrong tags either from original source or from old model i guess?

- configurable metadata fetch batch size (currently 256 hardcoded)

- [x] Support for pulling files from an open page in hydrus
  - [ ] Could also work with tag queries - in the scope of pages, we apply the query instead of just all tags in a domain to the domain, but only on files that are in the page(s) - need to confirm if this will actually work easily

- Hydrus file download to memory for remote clients/file locations
  - BTW: Hydrus has option to compress files on host before serving over API, may be useful?

- file domains - unlikely, i dont use them at all and dont plan to

- Character IP mapping support
  - (vibe) also find out how to make my own or if i just need full metadata for that and have the math done on full post metadata to see how often series tags are together with what character tags, maybe some of the e6 people already have some process open source
