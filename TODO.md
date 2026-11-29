# TODO

- setting for if max keyframes couldnt be reached (not enough keyframes), fill up to `max_keyframes` using uniform extraction

- option to discard "empty"/flat color frames, with threshold on whats acceptable?

- move threshold adjustment to output filter so it can be per model?
  - keep disabled as long as video / anim setting is disabled (default)
  - add math methods as option to tlt transform so its not only relative offset

- reusable function to handle "file(s)" thing and correctly show either plural or singular

- supported models doc should probably show tag amount and link to them or something, also have vibe have some description and note field(s) or such to be able to give more info on a model or family

- move add/remove tags to output filter?
  - also move model specific destination tag services there since it kinda doesnt fit to models page

- Character IP mapping support
  - (vibe) also find out how to make my own or if i just need full metadata for that and have the math done on full post metadata to see how often series tags are together with what character tags, maybe some of the e6 people already have some process open source

- (vibe - ModelPlugin Metadata) Recommended thresholds for each model, in extra column in SUPPORTED_MODELS.md

- show at the end of processing summary another summary of why files were skipped, most often expected cause is likely no tags were emitted (eg all below threshold)
  - as example, this is possible if only rating tags are to be emitted from pixai-tagger-v1.0 and the recommended threshold is used, however the recommended threshold for rating category is an averaged out score of each rating tag, and in reality the recommended thresholds for each rating tag are WIDELY different (see best_threshold csv of animetimm tags) so for general, suggestive and questionable the ideal threshold is actually lower (i think)

- Consider: improve descriptiveness of config option's descriptions in config.py so they are more informative as tooltips in the GUI

- Something to do infer-only, but not send to push queue?
  - ~~DB currently does not save whether something has been successfully pushed and all~~
  - Would this even be useful?

## TODO For User Interface

- separate window for viewing logs in a table?
  - spawned from menu bar, will show latest to oldest
  - updates automatically like vscode (streaming content?)
  - displays info in a table with log level, time, module, line being columns?
  - options for filtering/sorting by log level, time etc

- Show extra validation error/warning (warning needs to be implemented, separate from errors) when:
  - E: Unkown tag service key is set in a combobox (eg when user loaded old config but the tag service doesnt exist anymore)
  - W: When a user inputted category is present but appears never in relation to any model ID; its an unkown category
    - Note on reasoning behind this: The metadata that presents which categories a model plugin/ID outputs is not a hard requirement, custom model files can also be used which may be finetunes and simply just work with existing code, but output undocumented categories

- Hash input widget below page queries or so, ie turning --extra-hash-file into a real config.py option
  - Actually, better would probably be to just open file dialog to the file and save path to file? I kinda don't want having to store a bunch of hashes in toml file (in theory the tag-related options can also fill up to a large amount, but not nearly as easily at least)
    - Or even less involved: we have cli arg options and such in launch dialog, then it's not tied to the UI and it's not expected to be saved
      - [ ] For now can just be a normal textbox, that is missing anyway (needs to have --no-preview locked there or something idk, or let user remove it and let them be on their own if they change any of that in the first place)

- [ ] A way to show info about model, description, extra notes, etc
  - [ ] Example: PixAI tagger having their funny rating tags be non-'standard'  ('rating:g' instead of 'general')
  - [ ] Info should be provided by vibe (?)
    - should probably go into a markdown file too so theres not a reliance on UI for this stuff
- [ ] Model inference tryout/preview module (should be done only after availability and variant stuff is finished)
  - [ ] Show on model page, on launch dialog, or both?
  - [ ] while it is supposed to be a tryout module, it can be used at the same time as just a viewer for the
  - [ ] Since model files are present for this to work, it opens up possibilities for improving UX in relation for user to understand model and it's better
    - [ ] Tag search/inspection module/widget could be useful
    - [ ] Should probably see that all the extra modules/widgets that are independent from the HyVis Configurator are in separate files, maybe make other repo or subfolder for it so I can reuse same thing for different project

- Low priority: Create custom base/primitive widgets like Custom QButtons and use throughout UI to have better control over them
  - Increase size of widgets by a bit so they are easier to hit, default Qt is kinda ass, but definitely not unusable, might introduce other issues so idk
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

- (vibe) store param count for each model(-plugin)
  - what is this useful for
  - I'd have to calculate it using numel()/sfts metadata/onnx graph for each model
    - animetimm models already have info available on their readmes but not the rest
    - No, jtp3/hydra 3.5 is not 400m params, thats the siglip2 naflex base, jtp3's hydra head and other custom stuff makes it 501m params
  - could use jupyter notebook + google colab i guess to download each model and calc count and save

- make a textinput base widget that automatically adds a browse folder/file button
  - add a way for users to see what the final absolute path/dir is based on the input (relative path can be different based on from what dir hyvis/hyvis gui is launched)
  - also see video todo

- video/animation support; multiple modes (?)
  - Other possible options i guess, though multiple options would probably be nicest:
    - ~~every frame (too heavy but an option, maybe for gifs/very short vids)~~
    - ~~every nth frame (could do fps percentage based or hard user-set frame intervals)~~
    - [ ] keyframes only (if easily possible)
      - there's a few things here; unindexed av1, keyframe-only (intra?) codecs, other edge cases
    - [ ] investigate if WebM unusually slow
    - [ ] do analysis and find frames with cuts or scene changes (too heavy likely)
    - [ ] duplicate processing (would include loop, and possibly fades)
    - [ ] fade in/outs? this is not reliable so probably no, or as an experimental setting
  - [ ] UI for selecting/dropping video to see planning for that video
    - [ ] make new compound widget, re: textboxes with browse button, add drop support there too, show file path on there too so relative isnt a mystery
  - [ ] ability to set quality & format for disk frame cache

  - !IMPORTANT! If using PyAV - It requires Python 3.12 or higher (for v19+), HyVis currently requires 3.11 or higher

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
