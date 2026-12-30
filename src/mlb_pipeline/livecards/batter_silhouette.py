"""The batter's silhouette, as the catcher sees him.

WHERE IT CAME FROM. A black-on-white silhouette of a hitter in his stance
seen from behind, generated with an image model from a written prompt and
supplied by the account owner on 2026-09-22 (the prompt is in CLAUDE.md,
"The 16:9 post card"). Traced by ``scripts/trace_silhouette.py``: the
background flooded in from the border, the largest remaining component
kept, its outer boundary walked and simplified to 239 points at 1.2px.

Three drawn versions came before it - a stroked pictogram, a filled
outline, and a figure built from a joint skeleton - and each read as
clip art or a mannequin. A shape traced from a real body does not have
that problem, which is the whole reason this is data rather than code.
No free-licence rear-view batter existed to trace: every one in the
public-domain libraries is drawn from the front or the side.

Coordinates are the source image's own pixels (765x1024); the figure's
box is x 119..608, y 19..1004, soles at y=1004. As drawn he is
a right-hander seen from behind, bat cocked over the side away from the
plate, which is how he stands screen left in the catcher's view; the card
mirrors him for a left-hander.
"""

# The rulebook zone's own landmarks on THIS figure, in source pixels,
# measured from the silhouette's row-by-row width (2026-09-22): the top of
# the shoulders at ~272 where the torso widens below the neck, the top of
# the pants at 520 where the torso is narrowest, the legs parting at 655
# and the ankles at ~975. The zone runs from the midpoint of the first two
# to the hollow of the knee, midway down the leg. The card scales him so
# these two lines ARE the zone's top and bottom edges.
MID_TORSO_Y = 396               # (272 + 520) / 2: the top of the zone
KNEE_HOLLOW_Y = 790             # the bottom of the zone

SOURCE_SIZE = (765, 1024)
BBOX = (119, 19, 608, 1004)

OUTLINE = [tuple(int(v) for v in pair.split(",")) for pair in (
    "379,19 390,20 398,27 400,38 396,45 345,104 275,175 234,222 231,226 233,229 "
    "233,237 230,248 221,263 208,275 211,284 215,286 227,278 236,278 258,269 "
    "269,270 277,266 287,268 295,263 317,258 326,253 326,250 319,246 314,237 "
    "310,219 310,208 311,184 314,170 321,158 330,151 340,146 352,143 374,143 "
    "391,149 403,160 409,173 412,195 414,199 422,206 422,208 416,210 417,225 "
    "413,239 408,247 399,247 398,256 405,261 435,273 445,279 458,292 464,304 "
    "467,349 463,357 463,365 460,374 460,392 456,410 459,428 455,438 460,445 "
    "462,462 468,472 468,482 461,491 461,495 466,508 467,518 474,526 476,543 "
    "482,552 481,564 489,571 490,587 498,598 498,609 502,618 516,672 520,699 "
    "520,716 526,724 526,736 535,746 535,762 542,774 549,792 556,836 567,878 "
    "567,891 564,907 571,915 579,919 581,922 582,934 580,941 592,953 592,956 "
    "588,958 590,963 602,971 608,978 607,988 601,994 579,995 570,1001 564,999 "
    "560,1004 555,1004 552,1000 532,1002 528,992 531,982 531,957 525,948 526,938 "
    "519,934 521,916 513,907 502,881 485,817 484,804 478,793 478,784 470,776 "
    "466,766 456,756 446,727 436,708 397,653 388,644 382,641 377,641 345,674 "
    "326,701 304,727 285,763 271,776 267,788 257,801 251,821 233,862 227,883 "
    "220,895 205,912 205,930 198,939 194,939 191,943 186,963 181,972 182,982 "
    "180,988 176,993 172,994 166,989 156,989 153,993 148,992 145,988 139,989 "
    "135,982 123,979 119,968 121,961 135,948 137,944 137,941 133,940 133,937 "
    "147,927 146,921 150,916 148,905 152,897 163,887 164,872 168,857 192,788 "
    "205,762 217,746 216,740 218,734 228,727 229,715 237,701 239,683 244,663 "
    "262,614 268,604 268,592 274,587 274,578 278,573 278,566 283,561 283,556 "
    "286,552 286,540 291,534 290,527 294,520 294,516 284,507 278,496 276,473 "
    "267,442 256,394 254,377 239,364 212,366 205,370 196,372 187,360 160,363 "
    "144,363 137,361 122,351 120,346 122,332 140,299 155,286 155,278 163,266 "
    "161,260 162,256 172,253 180,236 188,226 192,226 198,222 212,221 217,223 "
    "221,219 265,165 316,93 366,32 "
).split()]
