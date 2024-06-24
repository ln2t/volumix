#!/usr/bin/env python3
"""BIDS app to compute volumes of anatomical structures from data preprocessed with FMRIPrep

Author: Antonin Rovai

Created: November 2022
"""

# imports
import argparse  # to deal with all the app arguments
import os  # to interact with dirs (join paths etc)
from utils.utils import *
from os.path import join  # to build input/tmp/output paths
from bids import BIDSLayout as bidslayout  # to handle BIDS data
from utils.utils import *  # custom utilities from the package
from pathlib import Path  # to create dirs
import sys  # to exit execution
from datetime import datetime  # for logging purposes
import numpy as np
import pandas as pd
import nibabel as nb
import json

space = 'MNI152NLin6Asym'
# space = 'MNI152NLin2009cAsym'

no_session_flag = 4.2  # used to for dummy value of session variable

def main():

    __version__ = open(join(os.path.dirname(os.path.realpath(__file__)),
                            'version')).read()
    msg_info("Version: %s"%__version__)

    #  setup the arguments
    parser = argparse.ArgumentParser(description = 'Entrypoint script.')
    parser.add_argument('bids_dir', help='The directory with the input '
                                         'dataset formatted according to '
                                         'the BIDS standard.')
    parser.add_argument('output_dir', help='The directory where the output '
                                           'files will be stored.')
    parser.add_argument('analysis_level', help='Level of the analysis that '
                                               'will be performed. '
                                               'Multiple participant level '
                                               'analyses can be run '
                                               'independently (in parallel)'
                                               ' using the same '
                                               'output_dir.',
                        choices = ['participant',
                                   'group'])
    parser.add_argument('--participant_label', help='The label(s) of the participant(s) that should be analyzed. The label corresponds to sub-<participant_label> from the BIDS spec (so it does not include "sub-"). If this parameter is not provided all subjects should be analyzed. Multiple participants can be specified with a space separated list.', nargs = "+")
    parser.add_argument('--rois',
                        help='Name of the Regions of interest, as found in the fmriprep dseg table. Several rois can be entered.',
                        nargs="+")
    parser.add_argument('--skip_bids_validator', help='Whether or not to perform BIDS dataset validation', action='store_true')
    parser.add_argument('--fmriprep_dir', help='Path of the fmriprep derivatives. If ommited, set to bids_dir/derivatives/fmriprep')
    parser.add_argument('--show_rois',
                        help='Shows available rois and exit. Caution: quite long list!', action='store_true')
    parser.add_argument('-v', '--version', action='version', version='BIDS-App example version {}'.format(__version__))
    #  parse
    args = parser.parse_args()

    # check 1: bids_dir exists?
    if not os.path.isdir(args.bids_dir):
        msg_error("Bids directory %s not found." % args.bids_dir)
        sys.exit(1)
    else:
        #  fall back to default if argument not provided
        bids_dir = args.bids_dir

    #if not args.skip_bids_validator:
        # todo: check if bids-validator is in path. Alternative: directly
        #  call the appropriate pip package - see example in fmriprep
        # todo: restore this part.
        # run('bids-validator --ignoreWarnings %s' % args.bids_dir)
    #else:
    #    msg_info("Skipping bids-validation")

    # initiate BIDS layout
    msg_info("Indexing BIDS dataset...")
    layout = bidslayout(args.bids_dir)

    # check : valid subjects?
    subjects_to_analyze = []

    if args.participant_label:  # only for a subset of subjects
        subjects_to_analyze = args.participant_label
        # in that case we must ensure the subjects exist in the layout
        for subj in subjects_to_analyze:
            if subj not in layout.get_subjects():
                msg_error("Subject %s in not included in the "
                          "bids database." % subj)
                sys.exit(1)
    else:  # for all subjects
        subjects_to_analyze = layout.get_subjects()

    #  fmriprep dir definition
    if args.fmriprep_dir:
        fmriprep_dir = args.fmriprep_dir
    else:
        fmriprep_dir = join(args.bids_dir, "derivatives", "fmriprep")

    # check: fmriprep dir exists?
    if not os.path.isdir(fmriprep_dir):
        msg_error("fmriprep dir %s not found." % fmriprep_dir)

    layout.add_derivatives(fmriprep_dir)

    # create output dir
    Path(args.output_dir).mkdir(parents=True, exist_ok=True)

    # initiate dataset_description file for outputs
    dataset_description = os.path.join(args.output_dir,
                                       'dataset_description.json')
    with open(dataset_description, 'w') as ds_desc:
        # todo: get the correct BIDS version
        ds_desc.write(('{"Name": "volumix", "BIDSVersion": "x.x.x", '
                       '"DatasetType": "derivative", "GeneratedBy": '
                       '[{"Name": "volumix"}, {"Version": "%s"}]}')
                      % __version__.rstrip('\n'))
        ds_desc.close()

    # add output dir as BIDS derivatives in layout
    layout.add_derivatives(args.output_dir)

    # get absolute path for our outputs
    output_dir = layout.derivatives['volumix'].root

    # print some summary before running
    msg_info("Bids directory: %s" % bids_dir)
    msg_info("Fmriprep directory: %s" % fmriprep_dir)
    msg_info("Subject(s) to analyse: %s" % subjects_to_analyze)

    # main section

    # load dseg info in fmriprep output dir (index and name of labels)
    try:
        dseg_table = layout.get(suffix='dseg', desc='aparcaseg', space=None, extension='.tsv')[0]
    except:
        msg_error('aparcaseg table file not found in fmriprep output.')

    dseg_table_data = pd.read_csv(dseg_table, sep='\t')

    if args.show_rois:
        msg_info('Available rois:')
        for stuff in dseg_table_data.values[:, 1]:
            print(stuff)
        sys.exit(0)

    if args.analysis_level == "participant":

        if args.rois:
            labels = args.rois
        else:
            msg_error('You forgot to specify regions of interest using the --rois argument.')
            sys.exit(1)

        # check that required labels by user actually exist
        valid_labels = set()
        for label in labels:
            if not label in dseg_table_data.name.values:
                msg_warning('Entered label %s is not available, skipping.' % label)
                continue
            valid_labels.add(label)

        # check that we have at least one valid roi:
        if len(valid_labels) == 0:
            msg_error('No valid roi.')
            sys.exit(1)

    # running participant level
    if args.analysis_level == "participant":

        # loop over subject to analyze
        for subject_label in subjects_to_analyze:

            # find all sessions
            if len(layout.get_sessions(subject=subject_label)) == 0:
                sessions = [no_session_flag]
            else:
                sessions = layout.get_sessions(subject=subject_label)
                msg_info('Found the following sessions for this subject: %s' % sessions)

            for session in sessions:

                # init a basic filter for layout.get()
                basic_filter = {}

                # add participant
                basic_filter.update(subject=subject_label)

                # add session, if any
                if not session == no_session_flag:
                    basic_filter.update(session=session)
                    msg_info('Running for session ses-%s' % session)

                # return_type will always be set to filename
                basic_filter.update(return_type='filename')

                msg_info("Running for participant %s" % subject_label)

                # create output_dir/sub-XXX directory

                if session == no_session_flag:
                    subject_output_dir = os.path.join(output_dir, "sub-" + subject_label)
                else:
                    subject_output_dir = os.path.join(output_dir,
                                                      "sub-" + subject_label, "ses-" + session)

                Path(subject_output_dir).mkdir(parents=True, exist_ok=True)

                # set paths for various outputs
                outputs = {}

                if session == no_session_flag:
                    subject_prefix = os.path.join(subject_output_dir, "sub-" + subject_label)
                else:
                    subject_prefix = os.path.join(subject_output_dir,
                                                  "sub-" + subject_label + "_ses-" + session)

                prefix = subject_prefix
                outputs['table'] = prefix + '_volumes.tsv'

                # add subject to filter
                dseg_filter = basic_filter.copy()
                dseg_filter.update(subject=subject_label, suffix='dseg', desc='aparcaseg', space=None)

                try:
                    dseg = layout.get(**dseg_filter)[0]
                except:
                    msg_warning('dseg file not found for subject %s, skipping.' % subject_label)
                    continue

                #get_volumes(dseg, dseg_table, labels)
                roi_size = dict()
                for label in valid_labels:

                    # get index of selected region - I'm sure there is a better way but let's move on.
                    # idx = dseg_table_data[dseg_table_data.isin([label]).any(1)].values[0][0]
                    idx = dseg_table_data[dseg_table_data["name"] == label]["index"].iloc[0]
                    # open dseg nifti file
                    data = nb.load(dseg).get_fdata()

                    # select voxels where value == idx and count them
                    n = len(data[data == idx])

                    # compute correspond volume using voxel size
                    # as per nibabel doc, volex sizes are the entries from 1 to 4 of pixdim in the nifti header
                    voxel_size = np.prod(nb.load(dseg).header['pixdim'][1:4])
                    roi_size[label] = n*voxel_size

                # we also compute eTIV and total gm
                [csf_file, gm_file, wm_file] = layout.get(**basic_filter, suffix='probseg', space=None)
                [csf_data, gm_data, wm_data] = [nb.load(csf_file).get_fdata(), nb.load(gm_file).get_fdata(),
                                                nb.load(wm_file).get_fdata()]
                sum_data = csf_data + gm_data + wm_data

                # update voxel size, just in case...
                voxel_size = np.prod(nb.load(wm_file).header['pixdim'][1:4])

                gm = len(gm_data[gm_data > 0]) * voxel_size
                roi_size['gm-total'] = gm

                etiv = len(sum_data[sum_data > 0])*voxel_size
                roi_size['etiv'] = etiv

                # save to file
                roi_df = pd.DataFrame.from_dict(roi_size, orient='index')
                roi_df.to_csv(outputs['table'], sep='\t', header=False)

                # todo: save a json file with units of volume

    # running group level
    elif args.analysis_level == "group":

        all_vols_dict = dict()
        output_dir_group = os.path.join(output_dir, 'group')
        Path(output_dir_group).mkdir(parents=True, exist_ok=True)
        output_file = os.path.join(output_dir_group, 'volumes.tsv')
        output_json = os.path.join(output_dir_group, 'volumes.json')
        with open(output_json, 'w') as f:
            # todo: get the correct BIDS version
            f.write('{"Measure": "Volumes", "Units": "mm3"}')
            f.close()

        for subject_label in layout.get_subjects():

            # find all sessions
            if len(layout.get_sessions(subject=subject_label)) == 0:
                sessions = [no_session_flag]
            else:
                sessions = layout.get_sessions(subject=subject_label)
            for session in sessions:
                # init a basic filter for layout.get()
                basic_filter = {}
                # add participant
                basic_filter.update(subject=subject_label)
                # add session, if any
                if not session == no_session_flag:
                    basic_filter.update(session=session)
                    sub_ses_label = subject_label + '_ses-' + session
                else:
                    sub_ses_label = subject_label
                # return_type will always be set to filename
                basic_filter.update(return_type='filename')
                try:
                    path_file = layout.get(**basic_filter, suffix='volumes')[0]
                except:
                    continue
                all_vols_dict[sub_ses_label] = pd.read_csv(path_file, sep='\t', header=None)

        all_vols_dict_sorted = sorted(all_vols_dict.items())
        headers = []
        for item in all_vols_dict_sorted:
            subject = item[0]
            if session == no_session_flag:
                sub_ses_label = 'participant_id'
            else:
                msg_error('Datasets with sessions not yet supported for group analysis.')
            if len(headers) == 0:
                headers = item[1].values[:, 0]
                # save as first line in text file
                np.savetxt(output_file, np.insert(headers, 0, sub_ses_label), delimiter='\t', fmt='%s', newline='\t')
            row = item[1].values[:,1]
            with open(output_file, "ab") as f:
                f.write(b"\n")
                np.savetxt(f, np.insert(row, 0, 'sub-%s' % subject), delimiter='\t', fmt='%s', newline='\t')


    msg_info("The End!")

if __name__ == '__main__':
    main()
