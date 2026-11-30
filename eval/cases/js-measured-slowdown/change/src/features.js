export class FeatureSet {

	constructor() {

		this.used = new Set();

	}

	setUsed( name ) {

		this.used.add( name );

	}

	has( name ) {

		return this.used.has( name );

	}

}

export function detectFeatures( materials ) {

	const features = new FeatureSet();
	for ( const m of materials ) {

		if ( m.sheen > 0 ) features.setUsed( 'SHEEN' );
		if ( m.transmission > 0 ) features.setUsed( 'TRANSMISSION' );
		if ( m.filmThickness > 0 ) features.setUsed( 'FILM' );

	}

	return features;

}
